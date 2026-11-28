# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""A library whose folder has gone - a network share whose server is away,
a mount point with nothing mounted, a drive unplugged.

On a share that has gone, every look at the disk can wait a minute or more,
or never come back. The window must open, and search, without waiting on
it: which files are there is found out on a worker thread, a library that
doesn't answer is asked once rather than at each of its folders, and it is
said to be not connected rather than its videos lost.
"""

import os
import threading
import time
from pathlib import Path

import pytest

from mediabrowser.core import library, store


def _video(path, name):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return {"type": "file", "path": str(path), "display_name": name, "auto_name": name,
            "duration": 200.0, "chapters": [
                {"index": 0, "title": "Opening", "start": 0.0, "end": 200.0,
                 "source": "manual"}]}


@pytest.fixture
def share_gone(monkeypatch):
    """os.listdir that, for anything under the folders put in it, waits as a
    share whose server has gone does - until released - and then fails. It
    records which threads asked."""
    real = os.listdir
    gone: list[str] = []
    asked: list[tuple[str, bool]] = []
    release = threading.Event()

    def listdir(path="."):
        path = str(path)
        if any(store.is_under(path, folder) for folder in gone):
            asked.append((path, threading.current_thread() is threading.main_thread()))
            release.wait(3)
            raise OSError(5, "Input/output error", path)
        return real(path)

    monkeypatch.setattr(os, "listdir", listdir)
    yield gone, asked, release
    release.set()


class TestPresence:
    def test_a_library_whose_folder_is_gone_is_not_connected(self, tmp_path):
        root = tmp_path / "Glass Harbor"  # never there
        seen = library.presence([(str(root), {"a": str(root / "x" / "One.mkv"),
                                              "b": str(root / "y" / "Two.mkv")})])
        assert seen.not_connected == (str(root),)
        assert seen.missing == {"a", "b"}
        assert not seen.connected(root / "x")

    def test_an_empty_mount_point_is_not_connected(self, tmp_path):
        # A share's mount point is often an empty folder while it's away.
        root = tmp_path / "nas"
        root.mkdir()
        seen = library.presence([(str(root), {"a": str(root / "Live" / "One.mkv")})])
        assert seen.not_connected == (str(root),)

    def test_a_library_that_answers_is_looked_through(self, tmp_path):
        root = tmp_path / "Lantern Field"
        present = _video(root / "Live" / "Here.mkv", "Here")
        seen = library.presence([(str(root), {
            "here": present["path"],
            "moved": str(root / "Live" / "Elsewhere.mkv"),
            "folder": str(root / "Gone" / "Also.mkv"),
        })])
        assert seen.not_connected == ()
        assert seen.missing == {"moved", "folder"}
        assert seen.gone_folders == {str(root / "Gone")}

    def test_a_share_that_doesnt_answer_is_asked_once_not_at_each_folder(
            self, tmp_path, share_gone):
        gone, asked, release = share_gone
        root = tmp_path / "Copper Coast"
        gone.append(str(root))
        videos = {f"v{i}": str(root / f"Show {i}" / "Live.mkv") for i in range(50)}
        start = time.monotonic()
        seen = library.presence([(str(root), videos)], timeout=0.2)
        assert time.monotonic() - start < 2
        assert seen.not_connected == (str(root),)
        assert seen.missing == set(videos)
        assert [path for path, _main in asked] == [str(root)]

        # Asked again while that look still hasn't come back: it isn't asked
        # again - the look under way is waited for, and still doesn't answer.
        seen = library.presence([(str(root), videos)], timeout=0.2)
        assert seen.not_connected == (str(root),)
        assert len(asked) == 1
        assert library.still_looking(root)
        release.set()

    def test_a_slow_answer_is_shared_with_whoever_asks_meanwhile(self, tmp_path, monkeypatch):
        root = tmp_path / "Slow Share"
        present = _video(root / "Live" / "Here.mkv", "Here")
        real, calls, go = os.listdir, [], threading.Event()

        def listdir(path="."):
            if str(path) == str(root):
                calls.append(path)
                go.wait(5)
            return real(path)

        monkeypatch.setattr(os, "listdir", listdir)
        first = threading.Thread(
            target=lambda: library.presence([(str(root), {"a": present["path"]})]))
        first.start()
        while not calls:
            time.sleep(0.01)
        threading.Timer(0.2, go.set).start()
        seen = library.presence([(str(root), {"a": present["path"]})])
        first.join()
        assert seen.not_connected == () and seen.missing == frozenset()
        assert len(calls) == 1

    def test_missing_videos_of_a_library_not_connected_are_said_so(self, tmp_path):
        root = tmp_path / "Glass Harbor"
        data = store.default_library(str(tmp_path))
        data["videos"] = {"a": {"path": str(root / "Live" / "One.mkv"), "display_name": "One"}}
        seen = library.presence([(str(root), {"a": data["videos"]["a"]["path"]})])
        groups = library.missing_by_folder(data, ["a"], seen)
        assert [(g["exists"], g["connected"]) for g in groups] == [(False, False)]


class TestStoreDoesntWaitOnTheShare:
    def test_a_known_library_loads_and_saves_without_looking_at_its_folder(
            self, tmp_path, monkeypatch):
        from mediabrowser.core import config

        monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
        monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "data" / "libraries")
        root = tmp_path / "Glass Harbor"
        data = store.default_library(str(root))
        data["videos"] = {"a": {"path": str(root / "One.mkv"), "display_name": "One",
                                "chapters": []}}
        store.save_library(data)

        real = Path.resolve

        def resolve(self, strict=False):
            # The app's own data folder is looked at; the library's isn't.
            if store.is_under(str(self), str(root)):
                raise AssertionError(f"looked at the disk for {self}")
            return real(self, strict)

        monkeypatch.setattr(Path, "resolve", resolve)
        loaded = store.load_library_for_root(str(root))
        assert list(loaded["videos"]) == ["a"]
        loaded["videos"]["a"]["display_name"] = "Renamed"
        store.save_library(loaded)
        assert store.as_stored(str(root)) == str(root)


PySide6 = pytest.importorskip("PySide6")


def _pump(until, timeout=5.0):
    from PySide6.QtWidgets import QApplication

    from tests.test_chapters_dialog import pump

    return pump(QApplication.instance(), until, timeout)


@pytest.fixture
def shelf(window, tmp_path, monkeypatch):
    """Two libraries on show: one here, one on a share that has gone."""
    from mediabrowser.core import artwork

    here, away = tmp_path / "Lantern Field", tmp_path / "nas" / "Glass Harbor"
    for root, names in ((here, ["Encore"]), (away, ["Northbound", "Paper Lanterns"])):
        data = store.default_library(str(root))
        data["videos"] = {name: _video(root / name / f"{name}.mkv", name) for name in names}
        store.save_library(data)
    covers = []
    monkeypatch.setattr(artwork, "is_resolved", lambda video_id: video_id in covers)
    monkeypatch.setattr(artwork, "find",
                        lambda video_id, video, release_id=None: covers.append(video_id))
    # The share goes: its folders aren't there any more.
    for name in ("Northbound", "Paper Lanterns"):
        (away / name / f"{name}.mkv").unlink()
        (away / name).rmdir()
    away.rmdir()
    window.show_libraries([str(here), str(away)])
    assert _pump(lambda: not window.looking_for_files())
    assert _pump(lambda: window._artwork_job is None)
    return window, str(here), str(away), covers


class TestTheWindow:
    def test_nothing_on_the_gui_thread_waits_on_a_share_that_has_gone(
            self, app, tmp_path, monkeypatch, share_gone):
        from mediabrowser.core import config
        from mediabrowser.gui.main_window import MainWindow

        gone, asked, release = share_gone
        monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
        monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "data" / "libraries")
        monkeypatch.setattr(config, "ARTWORK_DIR", tmp_path / "data" / "artwork")
        monkeypatch.setattr(config, "APP_SETTINGS_FILE", tmp_path / "data" / "settings.json")
        monkeypatch.setattr(library, "ANSWER_SECONDS", 0.2)
        here, away = tmp_path / "Lantern Field", tmp_path / "nas" / "Glass Harbor"
        for root, names in ((here, ["Encore"]), (away, [f"Show {i}" for i in range(30)])):
            data = store.default_library(str(root))
            data["videos"] = {n: _video(root / n / f"{n}.mkv", n) for n in names}
            store.save_library(data)
        settings = store.load_app_settings()
        settings["shown_libraries"] = [str(away), str(here)]
        store.save_app_settings(settings)
        gone.append(str(away))

        start = time.monotonic()
        window = MainWindow()  # as the app starts: both on show
        try:
            window.search.setText("encore")
            window._search_timer.timeout.emit()
            assert time.monotonic() - start < 2
            assert window.list.topLevelItemCount() == 1
            assert _pump(lambda: not window.looking_for_files())
            assert "Glass Harbor isn't connected" in window.status_label.text()
            assert asked and not any(main for _path, main in asked), asked
            # The share was asked once, at its own folder: not at each of its videos'.
            assert {path for path, _main in asked} == {str(away)}
        finally:
            release.set()
            window.close()

    def test_a_search_doesnt_look_at_the_files_again(self, shelf):
        window = shelf[0]
        window.search.setText("encore")
        window._search_timer.timeout.emit()
        assert not window.looking_for_files()
        window.set_sort("name")
        assert not window.looking_for_files()

    def test_a_library_not_connected_is_said_so_not_its_videos_lost(self, shelf):
        window, here, away, _covers = shelf
        status = window.status_label.text()
        assert "Glass Harbor isn't connected" in status
        assert "missing" not in status
        texts = [window.libraries.list.item(i).text()
                 for i in range(window.libraries.list.count())]
        assert [t for t in texts if "Not connected" in t] == [
            t for t in texts if t.startswith("Glass Harbor")]
        assert window._missing == {"Northbound", "Paper Lanterns"}

    def test_remove_missing_leaves_a_library_not_connected_alone(self, shelf, monkeypatch):
        from mediabrowser.gui.main_window import MainWindow

        window = shelf[0]
        monkeypatch.setattr(MainWindow, "_ask",
                            lambda self, *a, **k: pytest.fail("nothing to ask about"))
        window.remove_missing_videos()
        assert set(window.data["videos"]) == {"Encore", "Northbound", "Paper Lanterns"}
        assert "isn't connected" in window.status_label.text()

    def test_covers_arent_looked_for_on_a_share_that_has_gone(self, shelf):
        covers = shelf[3]
        assert covers == ["Encore"]

    def test_it_is_back_when_the_share_is(self, shelf, tmp_path):
        window, _here, away, _covers = shelf
        for name in ("Northbound", "Paper Lanterns"):
            _video(Path(away) / name / f"{name}.mkv", name)
        window.refresh_library()
        assert _pump(lambda: not window.looking_for_files())
        assert window._missing == set()
        assert "isn't connected" not in window.status_label.text()
        assert _pump(lambda: window._artwork_job is None)
        assert sorted(shelf[3]) == ["Encore", "Northbound", "Paper Lanterns"]

    def test_a_library_not_connected_is_asked_now_and_then_whether_its_back(self, shelf):
        window, _here, away, covers = shelf
        assert window._reask_timer.isActive()
        window._reask_not_connected()  # not back: nothing more is looked at
        assert _pump(lambda: window._reask_job is None)
        assert not window.looking_for_files()
        assert window._presence.not_connected == (away,)

        for name in ("Northbound", "Paper Lanterns"):
            _video(Path(away) / name / f"{name}.mkv", name)
        window._reask_not_connected()
        assert _pump(lambda: window._reask_job is None and not window.looking_for_files())
        assert window._presence.not_connected == ()
        assert window._missing == set()
        assert not window._reask_timer.isActive()
        assert _pump(lambda: window._artwork_job is None)
        assert sorted(covers) == ["Encore", "Northbound", "Paper Lanterns"]

    def test_its_videos_say_not_connected_not_missing(self, shelf):
        window = shelf[0]
        tiles = {window.grid.item(i).text().split("\n")[0]: window.grid.item(i).text()
                 for i in range(window.grid.count())}
        assert tiles["Northbound"].endswith("(not connected)")
        assert tiles["Encore"] == "Encore"
        rows = [window.list.topLevelItem(i).text(0)
                for i in range(window.list.topLevelItemCount())]
        assert "Paper Lanterns  (not connected)" in rows

    def test_playing_one_says_its_library_isnt_connected(self, shelf, monkeypatch):
        from mediabrowser.gui.main_window import MainWindow

        window = shelf[0]
        warned = []
        monkeypatch.setattr(MainWindow, "_warn", lambda self, title, text: warned.append(title))
        monkeypatch.setattr(window.player, "play",
                            lambda *a, **k: pytest.fail("nothing to play"), raising=False)
        window.play_chapter("Northbound", 0, audio_only=True)
        assert warned == ["Library not connected"]
