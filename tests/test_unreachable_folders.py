# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""A library whose folder has gone - a network share whose server is away,
a mount point with nothing mounted, a drive unplugged.

On a share that has gone, a look at the disk can wait for good. The window
must open, and search, without waiting on it: which files are there is
found out by a lister of each library's own, a library that doesn't answer
is asked once rather than at each of its folders, the look at it is ended
when it hasn't answered in ANSWER_SECONDS, and the library is said to be not
connected rather than its videos lost.
"""

import json
import os
import signal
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


class Share:
    """A share that has gone, for the listers: a look at anything under a
    folder put in `gone` waits as a dead share's does, for good (or `stall`
    seconds, then answers). What each lister asked is kept, with its pid."""

    def __init__(self, tmp_path):
        self.control, self.log = tmp_path / "share.json", tmp_path / "asked.log"
        self.gone: list[str] = []
        self.stall = 600.0
        self.write()

    def write(self):
        self.control.write_text(json.dumps({"gone": self.gone, "stall": self.stall}))

    def lister(self):
        return f"""\
import json, os, time
_control = json.load(open({str(self.control)!r}))
_real = os.listdir
def _listdir(path):
    with open({str(self.log)!r}, "a") as log:
        log.write(json.dumps([os.getpid(), path]) + "\\n")
    if any(path == g or path.startswith(g + "/") for g in _control["gone"]):
        time.sleep(_control["stall"])
    return _real(path)
os.listdir = _listdir
""" + library._LISTER

    def asked(self) -> list[tuple[int, str]]:
        if not self.log.exists():
            return []
        return [tuple(json.loads(line)) for line in self.log.read_text().splitlines()]

    def still_there(self, pid) -> bool:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except FileNotFoundError:
            return False
        return state != "Z"


@pytest.fixture
def share_gone(tmp_path, monkeypatch):
    """The listers see `Share`; and nothing in the app's own process may look
    at the share on the GUI thread."""
    share = Share(tmp_path)
    monkeypatch.setattr(library, "_LISTER", share.lister())
    real = os.listdir
    on_gui_thread: list[str] = []

    def listdir(path="."):
        if (any(store.is_under(str(path), g) for g in share.gone)
                and threading.current_thread() is threading.main_thread()):
            on_gui_thread.append(str(path))
        return real(path)

    monkeypatch.setattr(os, "listdir", listdir)
    share.on_gui_thread = on_gui_thread
    yield share
    for pid, _path in share.asked():
        if share.still_there(pid):
            os.kill(pid, signal.SIGKILL)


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

    def test_a_share_that_doesnt_answer_is_asked_once_and_the_look_ended(
            self, tmp_path, share_gone):
        root = tmp_path / "Copper Coast"
        share_gone.gone.append(str(root))
        share_gone.write()
        videos = {f"v{i}": str(root / f"Show {i}" / "Live.mkv") for i in range(50)}
        start = time.monotonic()
        seen = library.presence([(str(root), videos)], timeout=1.0)
        assert 1.0 <= time.monotonic() - start < 3
        assert seen.not_connected == (str(root),)
        assert seen.missing == set(videos)
        [(pid, path)] = share_gone.asked()
        assert path == str(root)
        # Ended, not left waiting on the share.
        deadline = time.monotonic() + 5
        while share_gone.still_there(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not share_gone.still_there(pid)

    def test_a_share_that_stops_answering_partway_is_not_connected(
            self, tmp_path, share_gone):
        root = tmp_path / "Copper Coast"
        here = _video(root / "Live" / "Here.mkv", "Here")
        share_gone.gone.append(str(root / "Live"))  # the library's own folder answers
        share_gone.write()
        seen = library.presence([(str(root), {"a": here["path"]})], timeout=1.0)
        assert seen.not_connected == (str(root),)
        assert seen.gone_folders == frozenset()

    def test_a_share_slow_but_answering_is_waited_for(self, tmp_path, share_gone):
        # Each answer within the time allowed, though all of them together
        # take longer: it's there.
        root = tmp_path / "Slow Share"
        videos = {f"v{i}": _video(root / f"Show {i}" / "Live.mkv", "Live")["path"]
                  for i in range(4)}
        share_gone.gone.append(str(root))
        share_gone.stall = 0.4
        share_gone.write()
        seen = library.presence([(str(root), videos)], timeout=1.5)
        assert seen.not_connected == () and seen.missing == frozenset()

    def test_a_library_whose_look_couldnt_be_ended_isnt_asked_again_meanwhile(
            self, tmp_path, share_gone, monkeypatch):
        # A look waiting on a FUSE share outlives even a kill until it
        # answers: asking again would only leave another lister waiting.
        root = tmp_path / "Copper Coast"
        share_gone.gone.append(str(root))
        share_gone.write()
        monkeypatch.setattr(library, "_end", lambda proc: None)
        videos = {"a": str(root / "Live" / "One.mkv")}
        assert library.presence([(str(root), videos)], timeout=0.5).not_connected
        start = time.monotonic()
        assert library.presence([(str(root), videos)], timeout=0.5).not_connected
        assert library.answering([str(root)], timeout=0.5) == []
        assert time.monotonic() - start < 0.4
        [(pid, _path)] = share_gone.asked()
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 5
        while library._ended[str(root)].poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
        # Gone: the next look is a new one.
        share_gone.gone.clear()
        share_gone.write()
        _video(root / "Live" / "One.mkv", "One")
        assert library.presence([(str(root), videos)], timeout=5).not_connected == ()

    def test_names_that_arent_utf8_come_back_as_they_are(self, tmp_path):
        root = tmp_path / "Lantern Field"
        (root / "Live").mkdir(parents=True)
        name = os.fsdecode(b"Caf\xe9.mkv")
        (root / "Live" / name).write_bytes(b"")
        seen = library.presence([(str(root), {"a": str(root / "Live" / name)})])
        assert seen.missing == frozenset()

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

        monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
        monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "data" / "libraries")
        monkeypatch.setattr(config, "ARTWORK_DIR", tmp_path / "data" / "artwork")
        monkeypatch.setattr(config, "APP_SETTINGS_FILE", tmp_path / "data" / "settings.json")
        monkeypatch.setattr(library, "ANSWER_SECONDS", 1.0)
        here, away = tmp_path / "Lantern Field", tmp_path / "nas" / "Glass Harbor"
        for root, names in ((here, ["Encore"]), (away, [f"Show {i}" for i in range(30)])):
            data = store.default_library(str(root))
            data["videos"] = {n: _video(root / n / f"{n}.mkv", n) for n in names}
            store.save_library(data)
        settings = store.load_app_settings()
        settings["shown_libraries"] = [str(away), str(here)]
        store.save_app_settings(settings)
        share_gone.gone.append(str(away))
        share_gone.write()

        start = time.monotonic()
        window = MainWindow()  # as the app starts: both on show
        try:
            window.search.setText("encore")
            window._search_timer.timeout.emit()
            assert time.monotonic() - start < 2
            assert window.list.topLevelItemCount() == 1
            assert _pump(lambda: not window.looking_for_files())
            assert "Glass Harbor isn't connected" in window.status_label.text()
            assert not share_gone.on_gui_thread, share_gone.on_gui_thread
            # The share was asked once, at its own folder: not at each of its videos'.
            assert {path for _pid, path in share_gone.asked()
                    if store.is_under(path, str(away))} == {str(away)}
        finally:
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
