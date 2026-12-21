# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Small things that got in the way: lists that jumped back to the top,
a window that couldn't be made narrow, names that lost where they came
from, settings that weren't kept - through the real window, offscreen.
"""

import pytest

from mediabrowser.core import config, store

PySide6 = pytest.importorskip("PySide6")


def _video(path, name, n_chapters=3, source="musicbrainz"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return {
        "type": "file",
        "path": str(path),
        "display_name": name,
        "duration": 100.0 * n_chapters,
        "chapters": [
            {"title": f"Song {i + 1}", "start": i * 100.0, "end": (i + 1) * 100.0,
             "source": source}
            for i in range(n_chapters)
        ],
    }


def _isolate(tmp_path, monkeypatch):
    from mediabrowser.core import artwork

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "libraries")
    monkeypatch.setattr(config, "ARTWORK_DIR", tmp_path / "artwork")
    monkeypatch.setattr(config, "LEGACY_LIBRARY_FILE", tmp_path / "library.json")
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(artwork, "is_resolved", lambda video_id: True)


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    from mediabrowser.gui.main_window import MainWindow

    _isolate(tmp_path, monkeypatch)
    root = tmp_path / "media"
    w = MainWindow()
    w.data = store.default_library(str(root))
    w.data["videos"] = {
        "live": _video(root / "Salt & Iron" / "Glass Harbor.mkv", "Glass Harbor", 60),
        "other": _video(root / "Paper Lanterns.mkv", "Paper Lanterns"),
    }
    w.refresh_library()
    w.show()
    yield w
    w.player.stop()
    w.close()


def _settle(app):
    for _ in range(3):
        app.processEvents()


class TestWidth:
    def test_manual_edit_does_not_set_how_narrow_the_window_can_be(self, window):
        # Manual Edit's page sets the narrowest the window can be while it is
        # open; the editor's chapter buttons, in one row, made it the widest.
        player_side = window.editor.splitter.widget(0).minimumSizeHint().width()
        chapters_side = window.editor.splitter.widget(1).minimumSizeHint().width()
        assert chapters_side < player_side / 2

    def test_on_every_page_the_window_fits_a_1280x800_screen(self, app, window):
        """1280x800 is the smallest screen the app is made for. Every page of the main
        area set how narrow the window could be, shown or not, and Manual Edit's made it
        1283 pixels on all of them (Dec 2026); a long name in its title, wider still.
        Now the page on show does, and Manual Edit hides the queue."""
        from mediabrowser.gui import main_window
        from tests.test_chapter_editor import FakePlayer

        window.resize(1280, 800)
        window.data["videos"]["live"]["display_name"] = " ".join(
            ["Glass Harbor - Live at Copperfield Hall 2026 (Anniversary Edition)"] * 2)
        narrowest = {}

        def look(page):
            _laid_out(app, window)
            narrowest[page] = window.minimumSizeHint().width()
            shown = window.pages.currentWidget()
            assert shown.width() >= shown.minimumSizeHint().width(), page  # nothing cut

        look("shelf")
        window.pages.setCurrentIndex(main_window.PAGE_EMPTY)
        look("welcome")
        window.open_video("live")
        look("detail")
        window.pages.setCurrentIndex(main_window.PAGE_VIDEO)
        look("video")
        window.pages.setCurrentIndex(main_window.PAGE_DETAIL)
        window.editor._player_factory = FakePlayer
        window.edit_chapters()
        look("Manual Edit")
        assert window.pages.currentWidget() is window.editor
        assert window.queue_dock.isHidden()
        window.editor.request_close()
        look("detail, after")
        assert not window.queue_dock.isHidden()
        assert max(narrowest.values()) <= 1280, narrowest
        assert window.width() <= 1280

    def test_a_long_title_playing_does_not_widen_the_window(self, app, window):
        _settle(app)
        before = window.minimumSizeHint().width()
        long = " / ".join(["Glass Harbor (Extended Live Version with Orchestra)"] * 4)
        window.now_playing_bar.show_playing(long, f"Audio · {long}", "live", "Glass Harbor")
        _settle(app)
        assert window.minimumSizeHint().width() == before


class TestChapterList:
    def test_renaming_keeps_the_list_where_it_was(self, app, window, monkeypatch):
        from PySide6.QtWidgets import QInputDialog

        window.resize(1400, 800)
        window.open_video("live")
        _settle(app)
        tree = window.detail.tree
        tree.verticalScrollBar().setValue(tree.verticalScrollBar().maximum() // 2)
        _settle(app)
        item = tree.itemAt(10, 40)
        tree.setCurrentItem(item)
        tree.topLevelItem(tree.indexOfTopLevelItem(item) + 1).setSelected(True)
        scrolled = tree.verticalScrollBar().value()
        picked = window.detail.selected_chapters()
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *args, **kwargs: ("Paper Lanterns", True)))
        window.rename_chapter(window.detail.selected_chapter())
        _settle(app)
        assert tree.verticalScrollBar().value() == scrolled
        assert window.detail.selected_chapters() == picked

    def test_ok_on_an_unchanged_name_keeps_where_it_came_from(self, window, monkeypatch):
        from PySide6.QtWidgets import QInputDialog

        window.open_video("other")
        monkeypatch.setattr(QInputDialog, "getText",
                            staticmethod(lambda *args, **kwargs: ("Song 2", True)))
        window.rename_chapter(1)
        assert window.data["videos"]["other"]["chapters"][1]["source"] == "musicbrainz"

    def test_edit_tracklist_marks_only_the_names_changed_as_yours(self, window, monkeypatch):
        from mediabrowser.gui.dialogs import edit_dialog

        window.open_video("other")
        monkeypatch.setattr(edit_dialog.EditTracklistDialog, "exec", lambda self: True)
        monkeypatch.setattr(edit_dialog.EditTracklistDialog, "titles",
                            lambda self: ["Song 1", "Glass Harbor", "Song 3"])
        window.edit_tracklist()
        chapters = window.data["videos"]["other"]["chapters"]
        assert [c["source"] for c in chapters] == ["musicbrainz", "manual", "musicbrainz"]
        assert chapters[1]["title"] == "Glass Harbor"


class TestEditTracklist:
    def test_editing_a_title_keeps_the_list_where_it_was(self, app):
        from mediabrowser.gui.dialogs.edit_dialog import EditTracklistDialog

        video = {"chapters": [{"title": f"Song {i}", "start": i * 100.0,
                               "end": (i + 1) * 100.0} for i in range(60)]}
        dialog = EditTracklistDialog(None, video)
        dialog.show()
        _settle(app)
        bar = dialog.tree.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        _settle(app)
        scrolled = bar.value()
        item = dialog.tree.itemAt(20, 40)
        row = dialog.tree.indexOfTopLevelItem(item)
        item.setText(2, "Glass Harbor")
        _settle(app)
        assert bar.value() == scrolled
        assert dialog._selected() == row
        assert dialog.titles()[row] == "Glass Harbor"
        dialog.close()


class TestQueue:
    def _entries(self, count):
        from mediabrowser.core.playback import QueueEntry

        return [QueueEntry("live", i, True, f"Song {i}", "Glass Harbor", 60.0)
                for i in range(count)]

    def test_removing_an_entry_keeps_the_list_where_it_was(self, app):
        from mediabrowser.gui.queue_panel import QueuePanel

        panel = QueuePanel()
        panel.resize(250, 400)
        panel.show()
        entries = self._entries(40)
        panel.show_queue(entries, 2)
        _settle(app)
        bar = panel.list.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        scrolled = bar.value()
        del entries[35]
        panel.show_queue(entries, 2)
        _settle(app)
        assert bar.value() == scrolled
        # The next entry playing is brought into view.
        panel.show_queue(entries, 3)
        _settle(app)
        assert bar.value() < scrolled

    def test_repeat_is_lit_while_it_repeats(self, app):
        from mediabrowser.gui.queue_panel import QueuePanel

        panel = QueuePanel()
        lit = []
        for _ in range(3):
            panel.repeat_button.click()
            lit.append((panel.repeat_button.text(), panel.repeat_button.isChecked()))
        assert lit == [("Repeat All", True), ("Repeat One", True), ("Repeat", False)]


def _laid_out(app, widget):
    for _ in range(5):
        app.processEvents()
        widget.layout().activate()


def _queue_buttons(panel):
    return [panel.shuffle_button, panel.repeat_button, panel.mode_button,
            panel.playlists_button, panel.remove_button, panel.clear_button]


def _rows(panel):
    """The tops of the rows Shuffle, Repeat, Audio and Playlists are on."""
    return sorted({button.y() for button in _queue_buttons(panel)[:4]})


def _every_button_reads_in_full(panel):
    """Each of the queue's buttons as wide as it asks to be at least (a tool button
    narrower than that has its label cut down: "S…e"), inside the panel, and none
    over another."""
    shown = [button for button in _queue_buttons(panel) if button.isVisible()]
    assert len(shown) == 6
    for button in shown:
        assert button.width() >= button.sizeHint().width(), button.text()
        assert panel.rect().contains(button.geometry()), button.text()
    for n, button in enumerate(shown):
        for other in shown[n + 1:]:
            assert not button.geometry().intersects(other.geometry()), (button.text(),
                                                                        other.text())


def _in_every_state(app, panel, check):
    """check(), with Repeat at each of its three and the queue as audio and as video."""
    for audio in (True, False):
        panel.set_audio_only(audio)
        for _ in range(3):
            panel.repeat_button.click()
            _laid_out(app, panel)
            check()


class TestTheQueueOnTheSmallestScreen:
    """1280x800, the smallest screen the app is made for, left the queue its narrowest
    while Manual Edit set the window's: its buttons were cut down to "S…e" and "R…t"
    there, and the empty queue's text cut off at both sides (lab, Dec 2026). It can
    still be dragged that narrow."""

    def test_at_1280x800_every_button_reads_in_full(self, app, window):
        window.resize(1280, 800)
        panel = window.queue_panel
        _laid_out(app, window)
        _in_every_state(app, panel, lambda: _every_button_reads_in_full(panel))
        window.enqueue_video("live")
        _laid_out(app, window)
        for row in range(3, 15):
            panel.list.item(row).setSelected(True)
        _laid_out(app, window)
        assert panel.remove_button.text() == "Remove 12"
        _every_button_reads_in_full(panel)

    def test_at_1280x800_the_empty_queues_text_is_all_there(self, app, window):
        window.resize(1280, 800)
        _laid_out(app, window)
        empty = window.queue_panel.empty
        assert empty.isVisible() and empty.wordWrap()
        assert empty.width() >= empty.minimumSizeHint().width()
        assert empty.height() >= empty.heightForWidth(empty.width())

    def test_at_its_narrowest_a_click_moves_no_button(self, app):
        """Repeat's and Audio's labels change as they are clicked: each is as wide as its
        widest, so a click never sends it, or the one beside it, to another row."""
        from mediabrowser.gui.queue_panel import QueuePanel

        panel = QueuePanel()
        panel.resize(panel.minimumWidth(), 500)
        panel.show()
        _laid_out(app, panel)
        where = [button.geometry() for button in _queue_buttons(panel)]
        _in_every_state(app, panel, lambda: _every_button_reads_in_full(panel))
        _in_every_state(app, panel, lambda: (
            [button.geometry() for button in _queue_buttons(panel)] == where
            or pytest.fail("a button moved")))
        panel.close()

    def test_wider_its_buttons_take_fewer_rows(self, app):
        from mediabrowser.gui.queue_panel import QueuePanel

        panel = QueuePanel()
        panel.show()
        rows = {}
        for width in (panel.minimumWidth(), 280, 600):
            panel.resize(width, 500)
            _laid_out(app, panel)
            _every_button_reads_in_full(panel)
            rows[width] = len(_rows(panel))
        panel.close()
        assert rows[600] == 1
        assert rows[280] == 2           # as many as before, at the queue's usual width
        assert rows[panel.minimumWidth()] >= rows[280]

    def test_a_long_title_is_cut_in_its_middle_not_scrolled_to(self, app):
        """The widest row set the list's width, and a narrow queue grew a scroll bar
        sideways to reach the rest of it; now each row is the list's width, its lines
        elided in the middle, and the whole title is in its tooltip."""
        from PySide6.QtCore import Qt

        from mediabrowser.core.playback import QueueEntry
        from mediabrowser.gui.queue_panel import QueuePanel

        long = "Ember / Tidewater (medley) - extended, with the Northbound Orchestra"
        panel = QueuePanel()
        panel.resize(panel.minimumWidth(), 500)
        panel.show()
        panel.show_queue([QueueEntry("live", 0, True, "Song 7", "Glass Harbor", 60.0),
                          QueueEntry("live", 1, True, long, "Glass Harbor", 60.0)], 0)
        _laid_out(app, panel)
        rows = panel.list
        assert rows.horizontalScrollBar().maximum() == 0
        assert rows.visualItemRect(rows.item(1)).width() <= rows.viewport().width()
        assert rows.textElideMode() == Qt.ElideMiddle
        assert long in rows.item(1).toolTip()
        panel.close()


class TestShelf:
    def test_the_video_picked_stays_picked(self, window):
        from mediabrowser.gui.grid_view import ROLE_VIDEO_ID

        for row in range(window.grid.count()):
            if window.grid.item(row).data(ROLE_VIDEO_ID) == "other":
                window.grid.setCurrentItem(window.grid.item(row))
        window.list.setCurrentItem(window.list.topLevelItem(1))
        picked = window.list.selected_video_id()
        window.hide_video("live")
        window.unhide_video("live")
        assert window.grid.selected_video_id() == "other"
        assert window.list.selected_video_id() == picked

    def test_a_folder_with_an_ampersand_keeps_it_in_the_menu(self, window):
        menu = window.grid.context_menu_for(window.grid.item(0))
        labels = [action.text() for action in menu.actions()]
        assert "Hide Folder “Salt && Iron”" in labels


class TestSearchBox:
    def test_ctrl_f_selects_what_is_there_and_esc_clears_it(self, app, window):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest

        window.activateWindow()
        QTest.qWaitForWindowActive(window)
        window.search.setText("glass")
        window.focus_search()
        assert window.search.selectedText() == "glass"
        QTest.keyClick(window.search, Qt.Key_Escape)
        assert window.search.text() == ""


class TestRemembered:
    def test_the_sort_and_the_window_are_kept_for_next_time(self, app, tmp_path, monkeypatch):
        from mediabrowser.gui import main_window

        _isolate(tmp_path, monkeypatch)
        first = main_window.MainWindow()
        first.show()
        first._choose_sort("duration", "Length")
        first.libraries_dock.hide()
        first.close()
        saved = store.load_app_settings()
        assert saved[main_window.SORT_SETTING] == "duration"
        assert set(saved[main_window.WINDOW_SETTING]) == {"geometry", "panels"}

        second = main_window.MainWindow()
        second.show()
        assert second.sort_button.text() == "Sort: Length"
        assert not second.libraries_dock.isVisible()
        second.close()

    def test_a_damaged_setting_is_ignored(self, app, tmp_path, monkeypatch):
        from mediabrowser.gui import main_window

        _isolate(tmp_path, monkeypatch)
        store.save_app_settings({main_window.WINDOW_SETTING: {"geometry": "not base64 ☃"},
                                 main_window.SORT_SETTING: "nonsense"})
        w = main_window.MainWindow()
        assert w.sort_button.text() == "Sort: Name"
        w.close()
