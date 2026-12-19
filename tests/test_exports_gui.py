# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""The window's part in exporting chapters and songs, and a DVD on the
shelf like any other video."""

import shutil

import pytest

from mediabrowser.core import chapter_export, library, store
from tests import dvd_builder


def _video(folder, name, *titles):
    path = folder / f"{name}.mkv"
    path.write_bytes(b"x")
    starts = [i * 100.0 for i in range(len(titles))]
    return {
        "type": "file", "path": str(path), "display_name": name,
        "duration": 100.0 * len(titles),
        "chapters": [{"start": s, "end": s + 100.0, "title": t, "source": "manual"}
                     for s, t in zip(starts, titles, strict=True)],
    }


@pytest.fixture
def shelf(window, tmp_path):
    media = tmp_path / "media"
    media.mkdir()
    window.data = store.default_library(str(media))
    window.data["videos"] = {
        "a": _video(media, "Glass Harbor - Copperfield Hall", "Paper Lanterns", "Northbound"),
    }
    window.refresh_library()
    return window


def _labels(menu):
    return [a.text() for a in menu.actions()]


def test_a_videos_menu_offers_both_exports(shelf):
    item = next(shelf.grid.item(i) for i in range(shelf.grid.count()))
    labels = _labels(shelf.grid.context_menu_for(item))
    assert "Export Chapters…" in labels and "Export Songs as Audio…" in labels


def test_a_chapters_menu_exports_the_selection_as_audio(shelf, monkeypatch):
    asked = []
    monkeypatch.setattr(shelf, "export_audio",
                        lambda video_id=None, indices=None: asked.append(indices))
    shelf.open_video("a")
    tree = shelf.detail.tree
    tree.topLevelItem(0).setSelected(True)
    tree.topLevelItem(1).setSelected(True)
    menu = shelf.detail.context_menu_for(tree.topLevelItem(1))
    action = next(a for a in menu.actions() if a.text() == "Export 2 Songs as Audio…")
    action.trigger()
    assert asked == [[0, 1]]


def test_export_chapters_saves_where_the_dialog_says(shelf, tmp_path, monkeypatch):
    from mediabrowser.gui import exports

    target = tmp_path / "out" / "chapters"
    target.parent.mkdir()
    cue = exports._filter(chapter_export.CUE)
    monkeypatch.setattr(exports.file_dialogs, "save_file_name",
                        lambda *a, **k: (str(target), cue))
    shelf.export_chapters("a")
    written = target.with_suffix(".cue")
    assert 'TITLE "Northbound"' in written.read_text(encoding="utf-8")
    assert "saved as CUE sheet" in shelf.status_label.text()
    # And the next starts in the same folder, in the same format.
    seen = {}

    def ask(parent, caption, default, filters, chosen):
        seen.update(default=default, chosen=chosen)
        return "", ""

    monkeypatch.setattr(exports.file_dialogs, "save_file_name", ask)
    shelf.export_chapters("a")
    assert seen["default"].startswith(str(target.parent)) and seen["chosen"] == cue


def test_export_chapters_refuses_a_library_folder(shelf, monkeypatch):
    from mediabrowser.gui import exports

    store.save_library(shelf.data)
    root = shelf.data["settings"]["library_root"]
    warned = []
    monkeypatch.setattr(exports.file_dialogs, "save_file_name",
                        lambda *a, **k: (f"{root}/c.xml", exports._filter("mkvmerge")))
    monkeypatch.setattr(exports.plain, "warning", lambda *a: warned.append(a[2]))
    shelf.export_chapters("a")
    assert warned and "never writes to" in warned[0]


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_a_dvd_is_on_the_shelf_and_opens_like_any_video(window, tmp_path):
    from mediabrowser.gui.dialogs.chapters_dialog import MENU_TAB_DVD, TAB_MENU, ChaptersDialog

    media = tmp_path / "Concerts"
    dvd_builder.build(media / "COPPERFIELD_HALL", titles=[(0.0, 8.0, 16.0)], seconds=24.0)
    window.data = library.rescan(media)
    window.refresh_library()
    (video_id, video), = window.data["videos"].items()
    window.open_video(video_id)
    assert "DVD title" in window.detail.meta.text()
    assert window.detail.tree.topLevelItemCount() == 3
    dialog = ChaptersDialog(window, video, str(media))
    assert dialog.tabs.tabText(TAB_MENU) == MENU_TAB_DVD
    assert not dialog.tabs.isTabEnabled(TAB_MENU)


# --- a save to a place that has stopped answering ---------------------------------


def _wait_for(condition, seconds=10.0):
    """Until `condition()` holds, the event loop running meanwhile."""
    import time

    from PySide6.QtWidgets import QApplication

    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "waited too long"
        QApplication.processEvents()
        time.sleep(0.01)


def _press_cancel_once_shown(app):
    """Cancel on the progress dialog, as soon as one is shown."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QApplication, QProgressDialog, QPushButton

    def look():
        shown = [w for w in QApplication.topLevelWidgets()
                 if isinstance(w, QProgressDialog) and w.isVisible()]
        if shown:
            shown[0].findChild(QPushButton).click()
        else:
            QTimer.singleShot(20, look)

    QTimer.singleShot(20, look)


@pytest.fixture
def stuck_folder(monkeypatch):
    """The folder chosen doesn't answer - a look at it waits, as on a share that
    has gone - until `release` is set (or five seconds have passed)."""
    import threading

    release = threading.Event()
    real = chapter_export.refused_destination

    def waits(path, fmt, roots):
        release.wait(5)
        return real(path, fmt, roots)

    monkeypatch.setattr(chapter_export, "refused_destination", waits)
    yield release
    release.set()


def test_cancel_gives_the_window_back_and_the_save_never_lands(shelf, tmp_path, monkeypatch,
                                                               stuck_folder, app):
    import threading
    import time

    from mediabrowser.gui import exports

    target = tmp_path / "out" / "chapters.cue"
    target.parent.mkdir()
    monkeypatch.setattr(exports.file_dialogs, "save_file_name",
                        lambda *a, **k: (str(target), exports._filter(chapter_export.CUE)))
    _press_cancel_once_shown(app)
    start = time.monotonic()
    shelf.export_chapters("a")
    assert time.monotonic() - start < 3, "the window was held"
    assert "cancelled" in shelf.status_label.text()

    stuck_folder.set()          # the share answers after all
    _wait_for(lambda: not any(t.name == "mediabrowser-user-file" and t.is_alive()
                              for t in threading.enumerate()))
    assert list(target.parent.iterdir()) == [], "nothing landed, nor was left half made"


def test_a_save_to_a_share_that_stops_answering_is_given_up(shelf, tmp_path, monkeypatch,
                                                           stuck_folder, app):
    import time

    from mediabrowser.core import disk
    from mediabrowser.gui import exports, plain

    target = tmp_path / "share" / "chapters.cue"
    target.parent.mkdir()
    real_remote = disk.remote
    monkeypatch.setattr(disk, "remote", lambda path, mountinfo=None: (
        str(path).startswith(str(tmp_path / "share")) or real_remote(path, mountinfo)))
    monkeypatch.setattr(disk, "answers", lambda path, timeout=None: False)
    monkeypatch.setattr(disk, "STALL_SECONDS", 0.3)
    monkeypatch.setattr(disk, "WATCH_SECONDS", 0.05)
    said = []
    monkeypatch.setattr(plain, "critical", lambda _parent, title, text: said.append(text))
    monkeypatch.setattr(exports.file_dialogs, "save_file_name",
                        lambda *a, **k: (str(target), exports._filter(chapter_export.CUE)))
    start = time.monotonic()
    shelf.export_chapters("a")
    assert time.monotonic() - start < 3
    assert said and "isn't answering" in said[0]
    stuck_folder.set()
    time.sleep(0.3)
    assert not target.exists()


def test_export_catalog_cancelled_never_lands(shelf, tmp_path, monkeypatch, app):
    import threading
    import time

    from mediabrowser.core import catalog
    from mediabrowser.gui import file_dialogs

    release = threading.Event()
    real = catalog.refused_destination

    def waits(path, roots):
        release.wait(5)
        return real(path, roots)

    monkeypatch.setattr(catalog, "refused_destination", waits)
    target = tmp_path / "out" / "catalog.json"
    target.parent.mkdir()
    monkeypatch.setattr(file_dialogs, "save_file_name", lambda *a, **k: (str(target), ""))
    _press_cancel_once_shown(app)
    start = time.monotonic()
    try:
        shelf.export_catalog()
        assert time.monotonic() - start < 3, "the window was held"
        assert "cancelled" in shelf.status_label.text()
    finally:
        release.set()
    _wait_for(lambda: not any(t.name == "mediabrowser-user-file" and t.is_alive()
                              for t in threading.enumerate()))
    assert list(target.parent.iterdir()) == []


def test_import_catalog_cancelled_reads_nothing_in(shelf, tmp_path, monkeypatch, app):
    import threading
    import time

    from mediabrowser.core import catalog
    from mediabrowser.gui import file_dialogs, plain

    release = threading.Event()
    asked_where = []
    monkeypatch.setattr(plain, "warning", lambda *args: asked_where.append(args))

    def read(path):
        release.wait(5)
        raise catalog.CatalogError("late")

    monkeypatch.setattr(catalog, "read", read)
    monkeypatch.setattr(file_dialogs, "open_file_name",
                        lambda *a, **k: (str(tmp_path / "catalog.json"), ""))
    monkeypatch.setattr(file_dialogs, "existing_directory",
                        lambda *a, **k: asked_where.append(a) or "")
    _press_cancel_once_shown(app)
    start = time.monotonic()
    try:
        shelf.import_catalog()
        assert time.monotonic() - start < 3, "the window was held"
        assert "cancelled" in shelf.status_label.text()
    finally:
        release.set()
    assert asked_where == []
