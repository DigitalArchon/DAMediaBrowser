# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Work that has to look at a share in the app's own process - a scan, the
audio measured for Identify and Detect Chapters, an export - ends by itself
when the share stops answering, and says so: it doesn't wait for good, nor
until someone presses Stop. Seen on hard NFS mounts (CachyOS, Fedora, Nov
2026): for minutes after its server has gone, the kernel answers for the
folder from what it remembers, and the first file looked at then waits for
good. Work that is moving along is never cut short, however long it takes."""

import os
import sys
import threading
import time
from pathlib import Path

import pytest

from mediabrowser.core import disk


@pytest.fixture
def share(monkeypatch, tmp_path):
    """tmp_path as a network share, quick to be found stuck. `answering` says
    whether it answers when asked (disk.answers); `asked` lists what was."""

    class Share:
        root = tmp_path / "share"
        answering = False
        asked: list = []

    def answers(path, timeout=None):
        Share.asked.append(str(path))
        return Share.answering

    real_remote = disk.remote
    monkeypatch.setattr(disk, "remote", lambda path, mountinfo=None: (
        str(path).startswith(str(tmp_path)) or real_remote(path, mountinfo)))
    monkeypatch.setattr(disk, "answers", answers, raising=False)
    monkeypatch.setattr(disk, "STALL_SECONDS", 0.3, raising=False)
    monkeypatch.setattr(disk, "WATCH_SECONDS", 0.05, raising=False)
    Share.asked = []
    return Share


@pytest.fixture
def stuck(monkeypatch):
    """Calls that wait, as a stat waits in the kernel on a hard NFS mount
    whose server has gone, until `release` is set (at the end of the test,
    as the share coming back)."""
    release = threading.Event()

    def wait_for_the_share(*args, **kwargs):
        release.wait(30)
        raise OSError(5, "the share came back too late")

    yield release, wait_for_the_share
    release.set()


class TestWatched:
    def test_work_standing_still_on_a_share_that_doesnt_answer_is_let_go_of(self, share):
        release, stops = threading.Event(), []

        def work(watch, stop):
            stops.append(stop)
            watch.beat(share.root / "Glass Harbor" / "Live.mkv")
            release.wait(30)
            return "late"

        start = time.monotonic()
        try:
            with pytest.raises(disk.ShareGone) as gone:
                disk.watched(str(share.root), work)
            assert time.monotonic() - start < 2
            assert "isn't answering" in str(gone.value)
            assert share.asked and stops[0].is_set()   # whatever it finds later isn't kept
        finally:
            release.set()

    def test_work_on_a_share_that_answers_is_waited_for(self, share):
        share.answering = True

        def work(watch, stop):
            time.sleep(1.0)     # slow, and no progress said: the share is asked
            return "done"

        assert disk.watched(str(share.root), work) == "done"
        assert share.asked

    def test_work_moving_along_is_never_asked_about(self, share):
        def work(watch, stop):
            for _ in range(12):
                time.sleep(0.1)
                watch.beat()
            return "done"

        assert disk.watched(str(share.root), work) == "done"
        assert share.asked == []

    def test_work_on_a_local_disk_isnt_watched(self, share, tmp_path):
        names = []

        def work(watch, stop):
            names.append(threading.current_thread().name)
            return 7

        assert disk.watched("/usr", work) == 7
        assert names == [threading.current_thread().name] and share.asked == []

    def test_a_cancel_reaches_the_work(self, share):
        cancel = threading.Event()
        cancel.set()
        assert disk.watched(str(share.root), lambda watch, stop: stop.is_set(), cancel)

    def test_what_the_work_raises_is_raised(self, share):
        def work(watch, stop):
            raise ValueError("a bad file")

        with pytest.raises(ValueError, match="a bad file"):
            disk.watched(str(share.root), work)


class TestAsked:
    def test_a_folder_and_a_file_that_answer(self, tmp_path):
        folder = tmp_path / "Copper Lantern"
        folder.mkdir()
        (folder / "Live.mkv").write_bytes(b"x" * 10000)
        assert disk.answers(folder, 10)
        assert disk.answers(folder / "Live.mkv", 10)
        # Not there is an answer too: only no answer is a share that has gone.
        assert disk.answers(folder / "Gone.mkv", 10)

    def test_no_answer_in_time_is_gone(self, monkeypatch):
        monkeypatch.setattr(disk, "_ANSWERS", "import time; time.sleep(30)")
        start = time.monotonic()
        assert not disk.answers("/", 0.5)
        assert time.monotonic() - start < 3


def _video(path, name, duration=6.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return {"type": "file", "path": str(path), "display_name": name, "auto_name": name,
            "duration": duration, "chapters": [
                {"index": 0, "title": "Opening", "start": 0.0, "end": duration,
                 "source": "manual"}],
            "fingerprint": [0, 0]}


class TestARescan:
    def test_it_ends_by_itself_when_a_file_waits_for_good(self, share, stuck, tmp_path,
                                                          monkeypatch):
        from mediabrowser.core import library, store

        release, wait_for_the_share = stuck
        root = share.root
        data = store.default_library(str(root))
        data["videos"] = {"a": _video(root / "Live" / "Northbound.mkv", "Northbound")}
        data["videos"]["a"]["display_name"] = "Named here"
        store.save_library(data)
        # The folder answers (from what the kernel remembers); its first file
        # doesn't - as the lstat resolving its path waited, live.
        monkeypatch.setattr(disk, "is_folder", lambda path, timeout=None: True)
        monkeypatch.setattr(store, "make_video_id", wait_for_the_share)
        saved = []
        real_save = store.save_library
        monkeypatch.setattr(store, "save_library", lambda d: (saved.append(d), real_save(d)))

        start = time.monotonic()
        with pytest.raises(library.LibraryUnavailable, match="isn't available right now"):
            library.rescan(str(root))
        assert time.monotonic() - start < 3
        release.set()      # the share answers after all: what the scan had isn't kept
        time.sleep(0.3)
        assert saved == []
        assert store.load_library_for_root(str(root))["videos"]["a"]["display_name"] == \
            "Named here"

    def test_a_scan_moving_along_slowly_isnt_cut(self, share, tmp_path, monkeypatch):
        from mediabrowser.core import ffprobe_chapters, library, store

        root = share.root
        for name in ("Paper Lanterns", "Ember", "Tidewater", "Northbound"):
            (root / f"{name}.mkv").parent.mkdir(parents=True, exist_ok=True)
            (root / f"{name}.mkv").write_bytes(b"")
        monkeypatch.setattr(disk, "is_folder", lambda path, timeout=None: True)

        def probe(path, cancel=None):
            time.sleep(0.2)     # each well within the stall, all of them beyond it
            return {"duration": 60.0, "chapters": [
                {"start": 0.0, "end": 60.0, "title": None}]}

        monkeypatch.setattr(ffprobe_chapters, "read_regular_file_info", probe)
        data = library.rescan(str(root))
        assert len(data["videos"]) == 4 and share.asked == []
        assert len(store.load_library_for_root(str(root))["videos"]) == 4


class TestMeasuringTheAudio:
    def test_identify_and_detect_chapters_end_by_themselves(self, share, stuck,
                                                            monkeypatch):
        from mediabrowser.core import audio_levels, autoname, library

        release, wait_for_the_share = stuck
        monkeypatch.setattr(library, "file_fingerprint", wait_for_the_share)
        path = str(share.root / "Copperfield Hall.mkv")
        start = time.monotonic()
        with pytest.raises(audio_levels.LevelsError, match="isn't answering"):
            audio_levels.measured(path, duration=720.0)
        # Identify's audio step asks the same way, and logs what it says.
        with pytest.raises(audio_levels.LevelsError, match="isn't answering"):
            autoname.Services("xml").levels({"path": path, "duration": 720.0},
                                            threading.Event())
        assert time.monotonic() - start < 5

    def test_detect_chapters_says_so(self, app, share, stuck, monkeypatch):
        from PySide6.QtWidgets import QApplication

        from mediabrowser.core import library
        from mediabrowser.gui import audio_analysis
        from tests.test_chapters_dialog import pump

        release, wait_for_the_share = stuck
        monkeypatch.setattr(library, "file_fingerprint", wait_for_the_share)
        failed = []
        video = {"type": "file", "path": str(share.root / "Copperfield Hall.mkv"),
                 "duration": 720.0}
        job = audio_analysis.start(None, video, threading.Event(), on_progress=lambda p: None,
                                   on_done=lambda levels: failed.append("done"),
                                   on_failed=failed.append)
        assert pump(QApplication.instance(), lambda: failed, 3)
        assert "isn't answering" in failed[0]
        assert job


def _fake_programs(folder: Path, ffmpeg: str) -> None:
    """ffprobe answering at once, and `ffmpeg` (Python) as ffmpeg."""
    folder.mkdir()
    (folder / "ffprobe").write_text(
        "#!/bin/sh\necho '{\"streams\": [{\"channels\": 2, \"sample_fmt\": \"fltp\"}]}'\n")
    (folder / "ffmpeg").write_text(f"#!{sys.executable}\n{ffmpeg}")
    for program in folder.iterdir():
        program.chmod(0o755)


# As ffmpeg reading from a share that has stopped answering: it reports, but
# no further along (ffmpeg 7 goes on printing while its reader waits).
STANDING_STILL = """\
import sys, time
for _ in range(600):
    print("out_time_us=1000000", flush=True)
    time.sleep(0.05)
"""

# A long film read from a slow share that answers: further along every time.
MOVING_ALONG = """\
import sys, time
for step in range(30):
    print(f"out_time_us={step * 100000}", flush=True)
    time.sleep(0.05)
open(sys.argv[-1], "wb").write(b"fLaC")
"""


class TestAnExport:
    def _export(self, tmp_path, share, monkeypatch, ffmpeg):
        from mediabrowser.core import audio_export
        from tests.test_audio_export import video

        _fake_programs(tmp_path / "bin", ffmpeg)
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}")
        source = share.root / "Copperfield Hall.mkv"
        v = dict(video(source), duration=3.0,
                 chapters=[{"start": 0.0, "end": 3.0, "title": "Northbound",
                            "source": "manual"}])
        songs = audio_export.plan(v, [0], tmp_path / "Phone", audio_export.FLAC)
        return audio_export.export_songs(v, songs, audio_export.FLAC,
                                         audio_export.Tags("Glass Harbor"))

    def test_one_whose_share_stops_answering_ends_by_itself(self, tmp_path, share,
                                                            monkeypatch):
        from mediabrowser.core import audio_export

        start = time.monotonic()
        with pytest.raises(audio_export.ExportError, match="isn't answering"):
            self._export(tmp_path, share, monkeypatch, STANDING_STILL)
        assert time.monotonic() - start < 3
        time.sleep(0.3)
        assert not list((tmp_path / "Phone").rglob("*.flac"))

    def test_a_long_one_moving_along_isnt_cut(self, tmp_path, share, monkeypatch):
        written = self._export(tmp_path, share, monkeypatch, MOVING_ALONG)
        assert [path.suffix for path in written] == [".flac"]
        assert share.asked == []


class TestTheWindow:
    @pytest.fixture
    def two_libraries(self, window, tmp_path):
        from mediabrowser.core import library, store

        here, away = tmp_path / "Meadow", tmp_path / "nas" / "Harbor"
        for root, name in ((here, "Silver Rain"), (away, "Copper Hymn")):
            data = store.default_library(str(root))
            data["videos"] = {name: _video(root / f"{name}.mkv", name)}
            store.save_library(data)
        window.show_libraries([str(here), str(away)])
        window._presence = library.Presence(not_connected=(str(away),))
        return window, str(here), str(away)

    def test_done_says_which_were_left_out(self, two_libraries, monkeypatch):
        from PySide6.QtWidgets import QApplication

        from mediabrowser.core import library, store
        from tests.test_chapters_dialog import pump

        window, here, away = two_libraries
        scanned = []

        def rescan(root_path, **kwargs):
            scanned.append(root_path)
            return store.load_library_for_root(root_path)

        monkeypatch.setattr(library, "rescan", rescan)
        window.rescan()
        assert pump(QApplication.instance(), lambda: not window._scanning, 5)
        assert scanned == [here]
        text = window.status_label.text()
        assert text.startswith("Done. 1 video found.")
        assert "Harbor wasn't rescanned: not connected." in text

    def test_a_failed_rescan_looks_again(self, two_libraries, monkeypatch):
        from PySide6.QtWidgets import QApplication

        from mediabrowser.core import library
        from mediabrowser.gui.main_window import MainWindow
        from tests.test_chapters_dialog import pump

        window, here, away = two_libraries
        assert pump(QApplication.instance(), lambda: not window.looking_for_files(), 15)
        window._presence = library.Presence()      # not known yet to be away
        warned, looked = [], []
        monkeypatch.setattr(MainWindow, "_warn", lambda self, title, text: warned.append(text))
        monkeypatch.setattr(window, "_look_for_files", lambda: looked.append(True))

        def rescan(root_path, **kwargs):
            raise library.LibraryUnavailable(f"{root_path} isn't available right now.")

        monkeypatch.setattr(library, "rescan", rescan)
        window.rescan()
        assert pump(QApplication.instance(), lambda: not window._scanning, 5)
        assert warned and "isn't available right now" in warned[0]
        assert looked


# As a share whose server has just gone: a stat or a listing is still answered
# from what the kernel remembers of it; the space on it (statvfs) is asked of
# the server, which doesn't answer (seen on NFS and SMB, Nov 2026).
JUST_GONE = "import os, time\nos.statvfs = lambda path: time.sleep(30)\n"


class TestTheServerItselfIsAsked:
    def test_a_look_at_a_folder(self, tmp_path, monkeypatch):
        monkeypatch.setattr(disk, "_ASK", JUST_GONE + disk._ASK)
        start = time.monotonic()
        assert disk.ask(tmp_path, 0.5) is None
        assert time.monotonic() - start < 3

    def test_the_watchdogs_question(self, tmp_path, monkeypatch):
        monkeypatch.setattr(disk, "_ANSWERS", JUST_GONE + disk._ANSWERS)
        assert not disk.answers(tmp_path, 0.5)

    def test_the_look_at_a_library(self, tmp_path, monkeypatch):
        from mediabrowser.core import library

        root = tmp_path / "Harbor"
        _video(root / "Northbound.mkv", "Northbound")
        monkeypatch.setattr(library, "_LISTER", JUST_GONE + library._LISTER)
        seen = library.presence([(str(root), {"a": str(root / "Northbound.mkv")})],
                                timeout=0.5)
        assert seen.not_connected == (str(root),)

    def test_a_share_that_answers_is_looked_at_as_before(self, tmp_path):
        from mediabrowser.core import library

        root = tmp_path / "Harbor"
        _video(root / "Northbound.mkv", "Northbound")
        assert disk.ask(root, 10) == (True, True, True)
        assert disk.answers(root / "Northbound.mkv", 10)
        seen = library.presence([(str(root), {"a": str(root / "Northbound.mkv")})])
        assert seen.not_connected == () and seen.missing == frozenset()
