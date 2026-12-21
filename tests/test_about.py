# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Help → About shows what the GPL asks an interactive program to: the
copyright, that there's no warranty, and the licence."""

from pathlib import Path

import pytest

from mediabrowser.core import config

PySide6 = pytest.importorskip("PySide6")

ROOT = Path(__file__).resolve().parent.parent


def test_it_gives_the_version_copyright_warranty_and_licence():
    from mediabrowser.gui.dialogs.about_dialog import LICENSE_URL, about_text

    text = about_text()
    assert config.VERSION in text and config.COPYRIGHT in text
    assert "without any warranty" in text and "version 3" in text and LICENSE_URL in text


def test_it_is_on_the_help_menu(window, monkeypatch):
    from mediabrowser.gui.dialogs import about_dialog

    shown = []
    monkeypatch.setattr(about_dialog.QMessageBox, "exec", lambda box: shown.append(box))
    help_menu = [a for a in window.menuBar().actions() if a.text() == "&Help"][0].menu()
    [action] = [a for a in help_menu.actions() if a.text().startswith("About")]
    action.trigger()
    [box] = shown
    assert config.VERSION in box.text()
    from PySide6.QtWidgets import QLabel
    label = box.findChild(QLabel, "qt_msgbox_label")
    assert not label.openExternalLinks(), "its links say where they go first (gui.links)"


def test_every_source_file_carries_the_licence():
    assert "GNU GENERAL PUBLIC LICENSE" in (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert 'license = "GPL-3.0-or-later"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    header = "SPDX-License-Identifier: GPL-3.0-or-later"
    # Kept byte for byte with every DA app's copy, which carries no header of its own
    # (tests/test_shared_code.py); the repository's licence is its licence too.
    shared = {ROOT / "mediabrowser" / "no_telemetry.py"}
    missing = [str(path) for folder in ("mediabrowser", "tests")
               for path in (ROOT / folder).rglob("*.py")
               if path not in shared and header not in path.read_text(encoding="utf-8")]
    assert not missing
