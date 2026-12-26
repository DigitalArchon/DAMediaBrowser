# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Skipped by the Last Scan: what the scan found and couldn't read, and why -
a disc image, a disc still being copied, a folder that couldn't be opened -
whether it isn't on the shelf or is there as it was known before.

Without it a scan that passes something over looks like a scan that doesn't
work. Nothing is changed here.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
)

from mediabrowser.gui.plain import tooltip

INTRO = (
    "The last scan found these and couldn't read them. Once what's said under one is "
    "put right, rescan."
)


def as_text(skipped: list[dict]) -> str:
    """The list as plain text, for the clipboard."""
    lines = [f"Skipped by the last scan ({len(skipped)}):"]
    for item in skipped:
        lines += ["", item["path"], f"  {item['why']}"]
    return "\n".join(lines)


class SkippedDialog(QDialog):
    def __init__(self, parent, skipped: list[dict]) -> None:
        super().__init__(parent)
        self.setWindowTitle("Skipped by the Last Scan")
        self.setModal(True)
        self.resize(760, 420)
        self.skipped = skipped

        intro = QLabel(INTRO)
        intro.setWordWrap(True)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QAbstractItemView.SingleSelection)
        # A path's end is what tells one from another.
        self.tree.setTextElideMode(Qt.ElideMiddle)
        for item in skipped:
            row = QTreeWidgetItem([item["path"]])
            row.setToolTip(0, tooltip(item["path"]))
            font = row.font(0)
            font.setBold(True)
            row.setFont(0, font)
            why = QTreeWidgetItem([item["why"]])
            why.setToolTip(0, tooltip(item["why"]))
            row.addChild(why)
            self.tree.addTopLevelItem(row)
        self.tree.expandAll()

        self.copy_button = QPushButton("Copy List")
        self.copy_button.setToolTip("Copy everything skipped, and why, as text")
        self.copy_button.clicked.connect(self.copy_list)
        close = QDialogButtonBox(QDialogButtonBox.Close)
        close.rejected.connect(self.reject)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.copy_button)
        buttons.addWidget(close)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)
        layout.addWidget(intro)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)

    def copy_list(self) -> None:
        QApplication.clipboard().setText(as_text(self.skipped))
        self.copy_button.setText("Copied")
