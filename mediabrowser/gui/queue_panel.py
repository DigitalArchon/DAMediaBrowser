# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""What is playing and what comes next, down the right.

The old UI had no queue at all: next and previous stepped within one video
and stopped at its edges, so playing a run of tracks across two discs meant
going back to the tree between each one.

Rows can be Ctrl- or Shift-selected several at a time, to remove or drag
together. A queue can be saved as a playlist, and the Playlists menu plays
saved ones - the window fills it (playlists_menu). The whole queue plays
as audio or as video, and the Audio / Video button switches it - what's
playing too, from the same moment.

The panel can be made as narrow as 190 pixels (a 1280x800 screen once left
it no wider): its buttons go on as many rows as that takes (FlowLayout),
each read in full, rather than all on one row cut down to "S…e".
"""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QItemSelectionModel, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QLabel,
    QLayout,
    QLayoutItem,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizePolicy,
    QStyledItemDelegate,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from mediabrowser.core import utils
from mediabrowser.core.playback import REPEAT_ALL, REPEAT_OFF, REPEAT_ONE
from mediabrowser.gui.plain import tooltip

# Cycled by the one Repeat button, in this order.
REPEAT_CYCLE = (REPEAT_OFF, REPEAT_ALL, REPEAT_ONE)
REPEAT_LABELS = {
    REPEAT_OFF: ("Repeat", "Play the queue through once"),
    REPEAT_ALL: ("Repeat All", "Start the queue again when it ends"),
    REPEAT_ONE: ("Repeat One", "Play this chapter over and over"),
}


class FlowLayout(QLayout):
    """Widgets left to right, on as many rows as the width takes, each row
    filled: of equal widths where each fits in an equal share, else each
    widened by the same amount. A widget is never given less than its size
    hint unless it is wider than the whole row."""

    def __init__(self, spacing: int = 6) -> None:
        super().__init__()
        self._items: list[QLayoutItem] = []
        self.setContentsMargins(0, 0, 0, 0)
        self.setSpacing(spacing)

    def addItem(self, item: QLayoutItem) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int) -> QLayoutItem | None:
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def expandingDirections(self) -> Qt.Orientation:
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._arrange(QRect(0, 0, width, 0), place=False)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._arrange(rect, place=True)

    def minimumSize(self) -> QSize:
        # As narrow as its widest widget, one to a row.
        size = QSize()
        for item in self._items:
            if not item.isEmpty():
                size = size.expandedTo(item.minimumSize())
        margins = self.contentsMargins()
        return size + QSize(margins.left() + margins.right(), margins.top() + margins.bottom())

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def _rows(self, width: int) -> list[list[QLayoutItem]]:
        """The widgets on each row, at this width."""
        margins = self.contentsMargins()
        room = width - margins.left() - margins.right()
        rows: list[list[QLayoutItem]] = []
        used = 0
        for item in self._items:
            if item.isEmpty():  # hidden
                continue
            wanted = min(item.sizeHint().width(), room)
            if rows and used + self.spacing() + wanted <= room:
                rows[-1].append(item)
                used += self.spacing() + wanted
            else:
                rows.append([item])
                used = wanted
        return rows

    def _arrange(self, rect: QRect, *, place: bool) -> int:
        """Lay the rows out in rect (place) or not: the height they take."""
        margins = self.contentsMargins()
        x0 = rect.x() + margins.left()
        room = rect.width() - margins.left() - margins.right()
        y = rect.y() + margins.top()
        rows = self._rows(rect.width())
        for row in rows:
            height = max(item.sizeHint().height() for item in row)
            if place:
                gaps = self.spacing() * (len(row) - 1)
                wanted = [min(item.sizeHint().width(), room) for item in row]
                share = (room - gaps) // len(row)
                if max(wanted) <= share:
                    widths = [share] * len(row)
                else:
                    extra = room - gaps - sum(wanted)
                    widths = [w + extra // len(row) for w in wanted]
                widths[-1] = room - gaps - sum(widths[:-1])  # what rounding left over
                x = x0
                for item, w in zip(row, widths, strict=True):
                    item.setGeometry(QRect(x, y, w, height))
                    x += w + self.spacing()
            y += height + self.spacing()
        if rows:
            y -= self.spacing()
        return y + margins.bottom() - rect.y()


class SteadyButton(QToolButton):
    """A tool button whose label changes as it is clicked, always as wide as
    its widest label: a click never moves it, nor what is beside it, from
    under the pointer."""

    def __init__(self, labels) -> None:
        super().__init__()
        self._labels = tuple(labels)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        metrics = self.fontMetrics()

        def width(label: str) -> int:  # as QToolButton measures its own
            return metrics.size(Qt.TextShowMnemonic, label).width()

        more = max(0, max(map(width, self._labels)) - width(self.text()))
        return QSize(hint.width() + more, hint.height())

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()


class RowAsWideAsTheList(QStyledItemDelegate):
    """Rows that ask for no width of their own, so that each is as wide as the
    list is and its lines are elided to fit (the list's textElideMode), rather
    than the widest setting the list's width and a scroll bar sideways."""

    def sizeHint(self, option, index) -> QSize:
        return QSize(0, super().sizeHint(option, index).height())


class QueuePanel(QWidget):
    entry_activated = Signal(int)
    audio_only_toggled = Signal(bool)  # the whole queue: audio (true) or video
    entries_removed = Signal(list)  # entry indices
    order_changed = Signal(list)  # every entry index, in the order now shown
    cleared = Signal()
    shuffle_toggled = Signal(bool)
    repeat_changed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self._repeat = REPEAT_OFF
        # (video id, chapter) of the entry the list last showed as playing.
        self._shown_current: tuple[str, int] | None = None

        # Without a minimum of its own the dock is sized by its widest row,
        # which on a long track name pushes the whole window wider.
        self.setMinimumWidth(190)

        self.list = QListWidget()
        self.list.setObjectName("queueList")
        self.list.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        # A long title is cut in its middle, whole in the row's tooltip, rather
        # than the list growing a scroll bar sideways in a narrow panel.
        self.list.setItemDelegate(RowAsWideAsTheList(self.list))
        self.list.setTextElideMode(Qt.ElideMiddle)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Dragging rows is how a queue gets reordered; the window turns the
        # resulting row move back into a queue move.
        self.list.setDragDropMode(QAbstractItemView.InternalMove)
        self.list.itemActivated.connect(self._on_activated)
        self.list.setContextMenuPolicy(Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._show_menu)
        self.list.itemSelectionChanged.connect(self._update_buttons)
        # A drag of several rows arrives as several moves; the order is read
        # once they're all done.
        self.list.model().rowsMoved.connect(lambda *_args: QTimer.singleShot(0, self._read_order))
        delete = QShortcut(QKeySequence(Qt.Key_Delete), self.list)
        delete.setContext(Qt.WidgetShortcut)
        delete.activated.connect(self._remove_selected)
        # The window fills the Playlists menu as it opens.
        self.playlists_menu: Callable[[QMenu], None] | None = None

        # Its lines wrapped too where the panel is narrower than they are, as
        # on a small screen.
        self.empty = QLabel("Nothing queued.\n\nPlay a chapter and\nthe rest follows it here.")
        self.empty.setObjectName("placeholder")
        self.empty.setAlignment(Qt.AlignCenter)
        self.empty.setTextFormat(Qt.PlainText)
        self.empty.setWordWrap(True)

        self.shuffle_button = QToolButton()
        self.shuffle_button.setText("Shuffle")
        self.shuffle_button.setCheckable(True)
        self.shuffle_button.setToolTip("Play the queue in a random order")
        self.shuffle_button.toggled.connect(self.shuffle_toggled)

        self.repeat_button = SteadyButton(label for label, _tip in REPEAT_LABELS.values())
        self.repeat_button.setText("Repeat")
        # Lit, as Shuffle is, while it repeats; _cycle_repeat sets which way.
        self.repeat_button.setCheckable(True)
        self.repeat_button.setToolTip(REPEAT_LABELS[REPEAT_OFF][1])
        self.repeat_button.clicked.connect(self._cycle_repeat)

        # Checked: the queue plays as video. Says which it plays as now.
        self.mode_button = SteadyButton(("Audio", "Video"))
        self.mode_button.setCheckable(True)
        self.mode_button.toggled.connect(lambda video: self.audio_only_toggled.emit(not video))

        self.playlists_button = QToolButton()
        self.playlists_button.setText("Playlists")
        self.playlists_button.setToolTip("Save this queue as a playlist, or play a saved one")
        self.playlists_button.setPopupMode(QToolButton.InstantPopup)
        self.playlists_button.setToolButtonStyle(Qt.ToolButtonTextOnly)
        menu = QMenu(self.playlists_button)
        menu.aboutToShow.connect(lambda: self._fill_playlists(menu))
        self.playlists_button.setMenu(menu)

        # Two to a row at the panel's usual width, all four on one in a wide
        # one, and one or two to a row in the narrowest.
        modes = FlowLayout()
        for button in (self.shuffle_button, self.repeat_button, self.mode_button,
                       self.playlists_button):
            # A tool button is as wide as its label and no wider, unless told.
            button.setSizePolicy(QSizePolicy.Minimum, QSizePolicy.Fixed)
            modes.addWidget(button)

        self.remove_button = QPushButton("Remove")
        self.remove_button.setToolTip("Take the selected chapters out of the queue (Delete)")
        self.remove_button.clicked.connect(self._remove_selected)
        self.clear_button = QPushButton("Clear")
        self.clear_button.clicked.connect(self.cleared)

        # "Remove 12" and Clear may not fit side by side in the narrowest.
        edits = FlowLayout()
        edits.addWidget(self.remove_button)
        edits.addWidget(self.clear_button)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.setSpacing(8)
        layout.addLayout(modes)
        layout.addWidget(self.empty, 1)
        layout.addWidget(self.list, 1)
        layout.addLayout(edits)

        self.show_queue([], None)
        self.set_audio_only(True)

    # --- population ------------------------------------------------------

    def show_queue(self, entries, current_index: int | None) -> None:
        # The same entry playing, or still none (one removed or moved
        # elsewhere): the list stays where it was scrolled. Another: it's
        # brought into view.
        playing = (
            (entries[current_index].video_id, entries[current_index].chapter_index)
            if current_index is not None and 0 <= current_index < len(entries) else None
        )
        same_current = playing == self._shown_current
        self._shown_current = playing
        scrolled = self.list.verticalScrollBar().value()
        self.list.blockSignals(True)
        self.list.clear()
        for i, entry in enumerate(entries):
            item = QListWidgetItem(
                f"{entry.title}\n{entry.video_name} · {utils.format_seconds(entry.duration)}"
            )
            item.setData(Qt.UserRole, i)
            item.setToolTip(tooltip(f"{entry.title}\n{entry.video_name}"))
            if i == current_index:
                from PySide6.QtGui import QColor, QFont

                font = QFont(item.font())
                font.setBold(True)
                item.setFont(font)
                item.setForeground(QColor("#7aa2f7"))
            self.list.addItem(item)
        self.list.blockSignals(False)

        if current_index is not None and 0 <= current_index < self.list.count():
            # Current - for the keyboard - but not selected: it's marked as
            # playing already, and a selection made to remove others mustn't
            # take it along.
            self.list.setCurrentRow(current_index, QItemSelectionModel.NoUpdate)
            if not same_current:
                self.list.scrollToItem(self.list.item(current_index))
        if same_current:
            self.list.verticalScrollBar().setValue(scrolled)

        has_entries = bool(entries)
        self.list.setVisible(has_entries)
        self.empty.setVisible(not has_entries)
        self.clear_button.setEnabled(has_entries)
        self.mode_button.setEnabled(has_entries)
        self._update_buttons()

    def set_audio_only(self, audio_only: bool) -> None:
        """Show how the queue plays, without asking for it to change."""
        self.mode_button.blockSignals(True)
        self.mode_button.setChecked(not audio_only)
        self.mode_button.blockSignals(False)
        self.mode_button.setText("Audio" if audio_only else "Video")
        self.mode_button.setToolTip(
            "The queue plays as audio - click to play all of it as video"
            if audio_only else "The queue plays as video - click to play all of it as audio"
        )

    def set_shuffle(self, on: bool) -> None:
        self.shuffle_button.setChecked(on)

    # --- actions ---------------------------------------------------------

    def _on_activated(self, item: QListWidgetItem) -> None:
        self.entry_activated.emit(self.list.row(item))

    def menu_for(self, item: QListWidgetItem) -> QMenu:
        entry_index = item.data(Qt.UserRole)
        menu = QMenu(self.list)
        play = menu.addAction("Play")
        play.triggered.connect(lambda: self.entry_activated.emit(entry_index))
        menu.addSeparator()
        remove = menu.addAction("Remove")
        chosen = self.selected_entries()
        targets = chosen if entry_index in chosen else [entry_index]
        if len(targets) > 1:
            remove.setText(f"Remove {len(targets)}")
        remove.triggered.connect(lambda: self.entries_removed.emit(targets))
        return menu

    def _show_menu(self, point) -> None:
        item = self.list.itemAt(point)
        if item is not None:
            self.menu_for(item).exec(self.list.viewport().mapToGlobal(point))

    def selected_entries(self) -> list[int]:
        return sorted(item.data(Qt.UserRole) for item in self.list.selectedItems())

    def _update_buttons(self) -> None:
        count = len(self.list.selectedItems())
        self.remove_button.setEnabled(count > 0)
        self.remove_button.setText(f"Remove {count}" if count > 1 else "Remove")

    def _remove_selected(self) -> None:
        chosen = self.selected_entries()
        if chosen:
            self.entries_removed.emit(chosen)

    def _read_order(self) -> None:
        order = [self.list.item(row).data(Qt.UserRole) for row in range(self.list.count())]
        if order != sorted(order):
            self.order_changed.emit(order)

    def _fill_playlists(self, menu: QMenu) -> None:
        menu.clear()
        if self.playlists_menu is not None:
            self.playlists_menu(menu)

    def _cycle_repeat(self) -> None:
        index = REPEAT_CYCLE.index(self._repeat)
        self._repeat = REPEAT_CYCLE[(index + 1) % len(REPEAT_CYCLE)]
        label, tooltip = REPEAT_LABELS[self._repeat]
        self.repeat_button.setText(label)
        self.repeat_button.setToolTip(tooltip)
        self.repeat_button.setChecked(self._repeat != REPEAT_OFF)
        self.repeat_changed.emit(self._repeat)
