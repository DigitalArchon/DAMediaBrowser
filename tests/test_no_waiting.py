# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""The app never freezes waiting for something, and the user stays in control:
a keyring nobody unlocks, a share that has gone, a program that won't end.
Each wait is bounded, and each Cancel lets go at once."""

import threading
import time

import keyring
import pytest

from mediabrowser.core import ai, creds
from tests.conftest import MemoryKeyring


class StuckKeyring(MemoryKeyring):
    """A keyring locked, its password prompt answered by nobody: every call
    waits until `answer` is set."""

    def __init__(self):
        super().__init__()
        self.answer = threading.Event()
        self.calls = []

    def get_password(self, service, username):
        self.calls.append(("get", username))
        self.answer.wait(30)
        return super().get_password(service, username)

    def set_password(self, service, username, password):
        self.calls.append(("set", username))
        self.answer.wait(30)
        super().set_password(service, username, password)


@pytest.fixture
def stuck_keyring(monkeypatch):
    monkeypatch.setattr(creds, "ANSWER_SECONDS", 0.3)
    backend = StuckKeyring()
    old = keyring.get_keyring()
    keyring.set_keyring(backend)
    yield backend
    backend.answer.set()
    deadline = time.monotonic() + 5
    while creds._current is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    keyring.set_keyring(old)


class TestTheKeyring:
    def test_a_keyring_that_doesnt_answer_is_given_up_on(self, stuck_keyring):
        start = time.monotonic()
        with pytest.raises(creds.NotAnswering):
            creds.get_secret("nanogpt_api_key")
        assert time.monotonic() - start < 1.5
        # As a locked keyring: no key.
        assert ai.stored_key() == ""

    def test_while_one_call_waits_the_next_dont_wait_behind_it(self, stuck_keyring):
        with pytest.raises(creds.NotAnswering):
            creds.get_secret("one")
        start = time.monotonic()
        for name in ("two", "three"):
            with pytest.raises(creds.NotAnswering):
                creds.get_secret(name)
        with pytest.raises(creds.NotAnswering):
            creds.set_secret("four", "x")
        assert time.monotonic() - start < 0.2
        assert stuck_keyring.calls == [("get", "one")]

    def test_a_write_given_up_on_isnt_made_late(self, stuck_keyring):
        stuck_keyring.store[(creds.SERVICE, "first")] = "kept"
        blocker = threading.Thread(target=lambda: _ignore(creds.get_secret, "first"))
        blocker.start()
        time.sleep(0.05)
        # Queued behind the read, which the keyring hasn't answered yet: given up on.
        with pytest.raises(creds.NotAnswering):
            creds.set_secret("second", "late")
        blocker.join()
        stuck_keyring.answer.set()
        deadline = time.monotonic() + 5
        while creds._current is not None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert creds.get_secret("second") is None
        assert ("set", "second") not in stuck_keyring.calls

    def test_once_it_answers_it_is_asked_as_before(self, stuck_keyring):
        stuck_keyring.store[(creds.SERVICE, "nanogpt_api_key")] = "sk-kept"
        with pytest.raises(creds.NotAnswering):
            creds.get_secret("nanogpt_api_key")
        stuck_keyring.answer.set()   # its password given
        deadline = time.monotonic() + 5
        while creds._current is not None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert creds.get_secret("nanogpt_api_key") == "sk-kept"

    def test_a_keyring_that_answers_is_unchanged(self, memory_keyring):
        creds.set_secret("name", "value")
        assert creds.get_secret("name") == "value"
        creds.delete_secret("name")
        creds.delete_secret("name")     # not there: no error
        assert creds.get_secret("name") is None
        assert creds.backend_error() is None


def _ignore(fn, *args):
    try:
        fn(*args)
    except Exception:  # noqa: BLE001
        pass


def _video(path, name):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return {"type": "file", "path": str(path), "display_name": name, "auto_name": name,
            "duration": 200.0, "chapters": [
                {"index": 0, "title": "Opening", "start": 0.0, "end": 200.0,
                 "source": "manual"}]}


class PromptingKeyring(MemoryKeyring):
    """keyring's Secret Service backend over a collection that is `locked`:
    any call then raises the desktop's unlock prompt (`prompts`), which stays
    up, queued behind the others, after the app has given up on it and quit
    (KDE Wallet, GNOME Keyring), and waits for its password (`answer`).
    creds._state, standing in for the Locked property, says what `locked` is
    (the `prompting` fixture): neither prompts."""

    def __init__(self):
        super().__init__()
        self.prompts = []
        self.locked = True
        self.answer = threading.Event()
        self.cancel = False         # the prompt answered with Cancel: it stays locked

    def _unlock(self, what):
        if self.locked:
            self.prompts.append(what)
            self.answer.wait(30)
            if self.cancel:
                from keyring.errors import KeyringLocked
                raise KeyringLocked("Failed to unlock the collection!")
            self.locked = False

    def get_password(self, service, username):
        self._unlock(("get", username))
        return super().get_password(service, username)

    def set_password(self, service, username, password):
        self._unlock(("set", username))
        super().set_password(service, username, password)


@pytest.fixture
def prompting(monkeypatch):
    monkeypatch.setattr(creds, "ANSWER_SECONDS", 0.3)
    backend = PromptingKeyring()
    old = keyring.get_keyring()
    keyring.set_keyring(backend)
    monkeypatch.setattr(creds, "_state", lambda b: (creds.LOCKED if b.locked else creds.OPEN)
                        if b is backend else creds.UNKNOWN)
    monkeypatch.setattr(creds, "_seen", [creds.UNKNOWN, float("-inf")])
    yield backend
    backend.answer.set()
    deadline = time.monotonic() + 5
    while creds._current is not None and time.monotonic() < deadline:
        time.sleep(0.01)
    keyring.set_keyring(old)


class TestALockedKeyring:
    """Each start's network status read the AI key, each read of a locked KDE
    Wallet raised its unlock prompt, and each prompt stayed after the app gave
    up on it 2 seconds later: one after another, a prompt for every start."""

    def test_what_the_app_reads_by_itself_raises_no_prompt(self, prompting, monkeypatch):
        from mediabrowser.core import reach, setlistfm

        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        monkeypatch.delenv(setlistfm.API_KEY_ENV, raising=False)
        prompting.store[(creds.SERVICE, ai.KEY_SLOTS[ai.NANOGPT][0])] = "sk-kept"
        start = time.monotonic()
        reach.services()                    # the window's network status, at every start
        settings = ai.load_settings()
        assert time.monotonic() - start < 0.3, "said at once, not waited for"
        assert prompting.prompts == [] and settings[ai.SETTING_KEY] == ""
        assert ai.not_ready(settings) == creds.LOCKED_SAID, "said as locked, not as no key"
        for call in (lambda: creds.get_secret("x"), lambda: creds.set_secret("x", "y"),
                     lambda: creds.delete_secret("x")):
            with pytest.raises(creds.Locked):
                call()
        assert creds.backend_error() == creds.LOCKED_SAID and creds.found_locked()
        assert prompting.prompts == []

    def test_what_the_user_does_asks_it_to_unlock_once(self, prompting, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        prompting.store[(creds.SERVICE, ai.KEY_SLOTS[ai.NANOGPT][0])] = "sk-kept"
        settings = ai.load_settings(unlock=True)           # an AI window opened
        assert prompting.prompts == [("get", ai.KEY_SLOTS[ai.NANOGPT][0])]
        assert "asks for its password" in ai.not_ready(settings)
        start = time.monotonic()
        assert "asks for its password" in ai.not_ready(ai.load_settings(unlock=True))
        with pytest.raises(creds.Unlocking):
            ai.store_key("sk-new")                         # Settings' Save
        assert time.monotonic() - start < 0.3 and len(prompting.prompts) == 1, "never a second"
        assert "asks for its password" in creds.backend_error()
        prompting.answer.set()                             # its password given
        deadline = time.monotonic() + 5
        while creds._current is not None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-kept"
        assert creds.backend_error() is None and not creds.found_locked()

    def test_a_keyring_with_no_collection_yet_holds_nothing_and_isnt_made_to_read(
            self, prompting, monkeypatch):
        monkeypatch.setattr(creds, "_state", lambda b: creds.NONE)
        assert creds.get_secret("x", unlock=True) is None
        creds.delete_secret("x")
        with pytest.raises(creds.Locked):
            creds.set_secret("x", "y")
        assert prompting.prompts == []

    def test_whether_it_is_locked_is_asked_without_unlocking_it(self, monkeypatch):
        import secretstorage
        from keyring.backends import SecretService
        from secretstorage.exceptions import ItemNotFoundException

        asked = []

        class Bus:
            def close(self):
                asked.append("closed")

        class Collection:
            locked = True

            def __init__(self, bus, path):
                asked.append(path)
                if path == "/gone":
                    raise ItemNotFoundException("No such object")

            def is_locked(self):
                return Collection.locked

            def unlock(self):
                raise AssertionError("never asked to unlock")

        monkeypatch.setattr(secretstorage, "dbus_init", Bus)
        monkeypatch.setattr(secretstorage, "Collection", Collection)
        backend = SecretService.Keyring()
        assert creds._state(backend) == creds.LOCKED
        assert asked == [creds.DEFAULT_COLLECTION, "closed"]
        Collection.locked = False
        assert creds._state(backend) == creds.OPEN
        backend.preferred_collection = "/gone"
        assert creds._state(backend) == creds.NONE
        asked.clear()
        assert creds._state(MemoryKeyring()) == creds.UNKNOWN and asked == []


class TestARescanCancelled:
    def test_a_scan_cancelled_saves_nothing_even_at_the_very_end(self, tmp_path):
        from mediabrowser.core import library, store
        from mediabrowser.core.scanner import ScanCancelled

        root = tmp_path / "Lantern Field"
        data = store.default_library(str(root))
        data["videos"] = {"a": _video(root / "Live" / "One.mkv", "One")}
        data["videos"]["a"]["display_name"] = "Named here"
        store.save_library(data)
        cancel = threading.Event()
        real_naming = library.name_single_chapters

        def cancelled_meanwhile(data):
            # Cancelled while the last look at the share kept the scan waiting.
            real_naming(data)
            cancel.set()

        def saved(*args, **kwargs):
            raise AssertionError("saved after a cancel")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(library, "name_single_chapters", cancelled_meanwhile)
            mp.setattr(store, "save_library", saved)
            with pytest.raises(ScanCancelled):
                library.rescan(str(root), cancel=cancel)
        assert store.load_library_for_root(str(root))["videos"]["a"]["display_name"] == \
            "Named here"

    @pytest.fixture
    def stuck_scan(self, window, tmp_path, monkeypatch):
        """A library whose rescan waits on a share that has gone: cancel or
        not, it doesn't come back until `release` is set."""
        from mediabrowser.core import library, store
        from mediabrowser.gui import main_window

        root = tmp_path / "nas" / "Glass Harbor"
        data = store.default_library(str(root))
        data["videos"] = {"a": _video(root / "Live" / "One.mkv", "One")}
        store.save_library(data)
        window.show_libraries([str(root)])
        release, started = threading.Event(), threading.Event()

        def rescan(root_path, **kwargs):
            started.set()
            release.wait(30)
            return store.load_library_for_root(root_path)

        monkeypatch.setattr(library, "rescan", rescan)
        monkeypatch.setattr(main_window, "LET_GO_SECONDS", 0.2)
        yield window, str(root), release, started
        release.set()

    def test_a_scan_waiting_on_a_share_is_let_go_of_after_cancel(self, stuck_scan):
        from PySide6.QtWidgets import QApplication

        from tests.test_chapters_dialog import pump

        window, root, release, started = stuck_scan
        window.rescan()
        assert started.wait(5)
        assert window._scanning
        window.cancel_scan()
        assert window._scanning      # given a moment to stop by itself
        assert pump(QApplication.instance(), lambda: not window._scanning, 3)
        assert window.rescan_action.isEnabled()
        assert "isn't answering" in window.status_label.text()
        # Should the share answer after all, what that scan had isn't taken.
        status = window.status_label.text()
        release.set()
        pump(QApplication.instance(), lambda: False, 0.3)
        assert window.status_label.text() == status
        assert not window._scanning

    def test_a_library_not_connected_isnt_rescanned_with_the_rest(self, stuck_scan):
        from mediabrowser.core import library

        window, root, _release, started = stuck_scan
        window._presence = library.Presence(not_connected=(root,))
        window.rescan()
        assert not started.wait(0.3)
        assert not window._scanning
        assert "isn't connected" in window.status_label.text()


class TestExportAudio:
    def test_cancel_ends_ffmpeg_that_prints_nothing(self):
        import sys

        from mediabrowser.core import audio_export

        cancel = threading.Event()
        threading.Timer(0.2, cancel.set).start()
        start = time.monotonic()
        # As ffmpeg reading from a share that has stalled: no progress, ever.
        with pytest.raises(audio_export.Cancelled):
            audio_export._run([sys.executable, "-c", "import time; time.sleep(60)"],
                              audio_export.Source(args=[]), 100.0, cancel, None)
        assert time.monotonic() - start < 3

    def test_stop_ends_the_probe_for_audio_streams(self, tmp_path, monkeypatch):
        # Before the first song, ffprobe is asked which audio streams the video
        # has. On a share that has gone it waits as ffmpeg would (seen on a
        # hard NFS mount, 2026-11-29): Stop ends it, not its own timeout.
        import os

        from mediabrowser.core import audio_export
        from tests.test_audio_export import video

        fake = tmp_path / "bin" / "ffprobe"
        fake.parent.mkdir()
        fake.write_text("#!/bin/sh\nexec sleep 60\n")
        fake.chmod(0o755)
        monkeypatch.setenv("PATH", f"{fake.parent}{os.pathsep}{os.environ.get('PATH', '')}")
        monkeypatch.setattr(audio_export, "PROBE_TIMEOUT_SECONDS", 6)
        songs = audio_export.plan(video(), [0], tmp_path / "Phone", audio_export.FLAC)
        cancel = threading.Event()
        threading.Timer(0.2, cancel.set).start()
        start = time.monotonic()
        with pytest.raises(audio_export.Cancelled):
            audio_export.export_songs(video(), songs, audio_export.FLAC,
                                      audio_export.Tags("Glass Harbor"), cancel=cancel)
        assert time.monotonic() - start < 3
        assert not (tmp_path / "Phone").exists() or not list((tmp_path / "Phone").rglob("*.flac"))

    def test_the_dialog_closes_when_the_export_wont_stop(self, app, tmp_path, monkeypatch):
        from PySide6.QtWidgets import QApplication, QDialog

        from mediabrowser.core import audio_export
        from mediabrowser.gui.dialogs import audio_export_dialog
        from mediabrowser.gui.dialogs.audio_export_dialog import AudioExportDialog
        from tests.test_audio_export import video
        from tests.test_chapters_dialog import pump

        release = threading.Event()

        def export_songs(*args, **kwargs):
            release.wait(30)     # ffmpeg waiting on a share that has gone
            return []

        monkeypatch.setattr(audio_export, "export_songs", export_songs)
        monkeypatch.setattr(audio_export_dialog, "LET_GO_SECONDS", 0.2)
        dialog = AudioExportDialog(None, "vid", video(), [0])
        finished = []
        dialog.finished.connect(finished.append)
        dialog._run(dialog.plan(), audio_export.FLAC, False)
        try:
            dialog.reject()      # Esc, or the window's close button
            assert dialog.status.text() == "Stopping…"
            assert pump(QApplication.instance(), lambda: finished, 3)
            assert finished == [QDialog.Rejected]
            release.set()
            pump(QApplication.instance(), lambda: False, 0.3)
            assert finished == [QDialog.Rejected] and dialog.written == []
        finally:
            release.set()


class TestQuitting:
    def test_the_app_ends_with_a_pool_still_at_work(self, tmp_path):
        # A frame grab queued in a pool when the window closes: Python would
        # wait for it, and every task queued behind it, before the process
        # ended. The exit handlers still run.
        import subprocess
        import sys

        done = tmp_path / "exit-handler-ran"
        script = f"""
import atexit, time
from concurrent.futures import ThreadPoolExecutor
from mediabrowser.gui import app
atexit.register(lambda: open({str(done)!r}, "w").close())
pool = ThreadPoolExecutor(1)
for _ in range(5):
    pool.submit(time.sleep, 30)
raise SystemExit(app._leave(3))
"""
        start = time.monotonic()
        ended = subprocess.run([sys.executable, "-c", script], timeout=60,
                               cwd=str(__import__("pathlib").Path(__file__).parent.parent))
        assert time.monotonic() - start < 10
        assert ended.returncode == 3
        assert done.exists()

    def test_quitting_leaves_no_program_behind(self, tmp_path):
        # An export's ffprobe waiting on a hard NFS mount whose server has gone,
        # when the app quits: left to it, it waited on as an orphan until the
        # share answered (seen on Fedora 44, 2026-11-29). The app quits with a
        # worker still in it, as there; the program is ended with it.
        import os
        import subprocess
        import sys

        pid_file = tmp_path / "pid"
        sleeper = (f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); "
                   "time.sleep(60)")
        script = f"""
import os, sys, threading, time
from mediabrowser.core import procs
from mediabrowser.gui import app
threading.Thread(target=procs.run, args=([sys.executable, "-c", {sleeper!r}],),
                 kwargs=dict(timeout=60, capture_output=True), daemon=False).start()
while not os.path.exists({str(pid_file)!r}):
    time.sleep(0.05)
raise SystemExit(app._leave(0))
"""
        ended = subprocess.run([sys.executable, "-c", script], timeout=60,
                               cwd=str(__import__("pathlib").Path(__file__).parent.parent))
        pid = int(pid_file.read_text())
        try:
            assert ended.returncode == 0
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    break
                time.sleep(0.05)
            else:
                pytest.fail("the program the app started outlived it")
        finally:
            try:
                os.kill(pid, 9)
            except ProcessLookupError:
                pass

    def test_with_nothing_at_work_it_ends_as_usual(self):
        import subprocess
        import sys

        ended = subprocess.run(
            [sys.executable, "-c",
             "from mediabrowser.gui import app\nprint(app._leave(0))"],
            capture_output=True, text=True, timeout=60,
            cwd=str(__import__("pathlib").Path(__file__).parent.parent))
        assert ended.stdout.strip() == "0"


@pytest.fixture
def unkillable(monkeypatch):
    """Programs a kill doesn't end - as one waiting on a FUSE share that has
    gone. Ended for real afterwards."""
    import subprocess

    from mediabrowser.core import procs

    started = []
    real_init = subprocess.Popen.__init__

    def init(self, *args, **kwargs):
        real_init(self, *args, **kwargs)
        started.append(self)

    monkeypatch.setattr(subprocess.Popen, "__init__", init)
    monkeypatch.setattr(subprocess.Popen, "kill", lambda self: None)
    monkeypatch.setattr(procs, "END_SECONDS", 0.2)
    yield
    monkeypatch.undo()
    for proc in started:
        proc.kill()
        proc.wait(5)


class TestAProgramThatWontEnd:
    SLEEPER = ["-c", "import time; time.sleep(60)"]

    def test_a_timeout_is_a_timeout(self, unkillable):
        import subprocess
        import sys

        from mediabrowser.core import procs

        start = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            procs.run([sys.executable, *self.SLEEPER], timeout=0.3, capture_output=True,
                      env=None)
        assert time.monotonic() - start < 2

    def test_a_frame_grab_gives_up(self, unkillable):
        import sys

        from mediabrowser.core import frames

        start = time.monotonic()
        assert frames.run_ffmpeg([sys.executable, *self.SLEEPER], timeout=0.3) == (None, b"")
        assert time.monotonic() - start < 3

    def test_ffprobe_gives_up(self, unkillable, monkeypatch):
        import sys

        from mediabrowser.core import ffprobe_chapters

        monkeypatch.setattr(ffprobe_chapters, "TIMEOUT_SECONDS", 0.3)
        start = time.monotonic()
        with pytest.raises(ffprobe_chapters.ProbeError):
            ffprobe_chapters._run_ffprobe([sys.executable, *self.SLEEPER])
        assert time.monotonic() - start < 3

    def test_a_program_called_off_is_ended_at_once(self):
        import subprocess
        import sys

        from mediabrowser.core import procs

        cancel = threading.Event()
        threading.Timer(0.2, cancel.set).start()
        start = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            procs.run([sys.executable, *self.SLEEPER], timeout=30, capture_output=True,
                      env=None, cancel=cancel)
        assert time.monotonic() - start < 2

    def test_a_program_not_called_off_runs_to_its_end(self):
        import sys

        from mediabrowser.core import procs

        done = procs.run([sys.executable, "-c", "import time; time.sleep(0.5); print('done')"],
                         capture_output=True, text=True, timeout=30,
                         cancel=threading.Event())
        assert (done.returncode, done.stdout) == (0, "done\n")

    def test_a_program_that_ends_is_unchanged(self):
        import sys

        from mediabrowser.core import procs

        done = procs.run([sys.executable, "-c", "import sys; print(sys.stdin.read() * 2)"],
                         input="ab", capture_output=True, text=True, timeout=30)
        assert (done.returncode, done.stdout) == (0, "abab\n")


class TestAStoredLibraryIsntLookedAt:
    """Forget, Locate, Delete Library Data, Reset, Restore Backups and the
    exports name a library by its stored folder: resolving it again would
    wait on a share that has gone."""

    @pytest.fixture
    def gone(self, tmp_path, monkeypatch):
        from pathlib import Path

        from mediabrowser.core import config, store

        monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
        monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "data" / "libraries")
        root = tmp_path / "nas" / "Glass Harbor"
        data = store.default_library(str(root))
        data["videos"] = {"a": {"type": "file", "path": str(root / "One.mkv"),
                                "display_name": "One", "chapters": []}}
        store.save_library(data)
        real = Path.resolve

        def resolve(self, strict=False):
            if store.is_under(str(self), str(root)):
                raise AssertionError(f"looked at the disk for {self}")
            return real(self, strict)

        monkeypatch.setattr(Path, "resolve", resolve)
        return str(root)

    def test_what_forgetting_deleting_and_resetting_say(self, gone):
        from mediabrowser.core import sharing

        assert "1 video" in sharing.forgetting(gone)
        assert "1 video" in sharing.erasing(gone)
        assert sharing.shared_with(gone) == []

    def test_a_backup_of_a_library_since_forgotten(self, gone, tmp_path):
        from mediabrowser.core import sharing, store

        forgotten = str(tmp_path / "nas" / "Glass Harbor" / "Old")
        assert not store.has_library(forgotten)
        sharing.backup_detail({"root": forgotten, "libraries": [forgotten], "videos": {},
                               "reason": "", "when": 0})

    def test_an_export_beside_a_library_on_a_share_that_has_gone(self, gone, tmp_path):
        from mediabrowser.core import catalog, chapter_export

        here = tmp_path / "Exports"
        here.mkdir()
        assert chapter_export.inside_library(here / "x.txt", [gone]) is None
        assert catalog.refused_destination(here / "c.json", [gone]) is None


class TestADialogOnAVideo:
    def test_what_was_measured_is_found_without_looking_at_the_file(
            self, tmp_path, monkeypatch):
        from mediabrowser.core import audio_levels, library
        from mediabrowser.gui import audio_analysis

        path = tmp_path / "Glass Harbor.mkv"
        path.write_bytes(b"x")
        levels = audio_levels.Levels(step=1.0, full=[0.0], bass=[0.0])
        monkeypatch.setattr(audio_levels, "read_levels", lambda *a, **k: levels)
        audio_levels.cached_levels(str(path), library.file_fingerprint(str(path)))

        def looked(*args):
            raise AssertionError("looked at the file")

        monkeypatch.setattr(library, "file_fingerprint", looked)
        video = {"type": "file", "path": str(path), "duration": 10.0}
        assert audio_analysis.cached(video) is levels
        assert audio_analysis.cached({**video, "path": str(tmp_path / "Other.mkv")}) is None
        audio_levels.clear_cache()
        assert audio_analysis.cached(video) is None

    def test_cancel_ends_measuring_that_prints_nothing(self, tmp_path, monkeypatch):
        import sys

        from mediabrowser.core import audio_levels

        real_popen = audio_levels.subprocess.Popen

        def popen(command, **kwargs):
            # ffmpeg reading from a share that has stalled: no progress, ever.
            return real_popen([sys.executable, "-c", "import time; time.sleep(60)"], **kwargs)

        monkeypatch.setattr(audio_levels.subprocess, "Popen", popen)
        cancel = threading.Event()
        threading.Timer(0.2, cancel.set).start()
        start = time.monotonic()
        with pytest.raises(audio_levels.Cancelled):
            audio_levels.read_levels(str(tmp_path / "x.mkv"), duration=100.0, cancel=cancel)
        assert time.monotonic() - start < 3


class TestShowInFileManager:
    def test_neither_the_folder_nor_the_file_manager_is_waited_on(self, app, monkeypatch):
        from pathlib import Path

        from mediabrowser.gui import reveal

        def looked(self, *args, **kwargs):
            raise AssertionError(f"looked at the disk for {self}")

        opened = []
        monkeypatch.setattr(reveal, "_open_folder", opened.append)
        # The disk is out of bounds only for the call: pytest itself looks at files
        # to report a failure.
        with monkeypatch.context() as during:
            during.setattr(Path, "exists", looked)
            during.setattr(Path, "is_dir", looked)
            start = time.monotonic()
            shown = reveal.show_in_file_manager(
                {"type": "file", "path": "/mnt/nas/Glass Harbor/Live/One.mkv"})
            took = time.monotonic() - start
        reveal._waiting.clear()
        assert shown and took < 1
        # No file manager was there to ask (conftest's session bus answers nobody), so
        # the folder was opened - by the stand-in - and not the desktop's own.
        assert opened == [Path("/mnt/nas/Glass Harbor/Live")]

    def test_no_test_reaches_the_desktops_session_bus(self, app):
        from PySide6.QtDBus import QDBusConnection

        assert not QDBusConnection.sessionBus().isConnected()

    def test_a_video_whose_library_isnt_connected_says_so(self, window, tmp_path,
                                                          monkeypatch):
        from mediabrowser.core import library, store
        from mediabrowser.gui import reveal

        root = tmp_path / "nas" / "Glass Harbor"
        data = store.default_library(str(root))
        data["videos"] = {"a": _video(root / "Live" / "One.mkv", "One")}
        store.save_library(data)
        window.show_libraries([str(root)])
        window._presence = library.Presence(missing=frozenset({"a"}),
                                            not_connected=(str(root),))
        window._missing = {"a"}
        monkeypatch.setattr(reveal, "show_in_file_manager",
                            lambda video: pytest.fail("nothing to show"))
        window.reveal_video("a")
        assert "isn't connected" in window.status_label.text()


class TestResetChapters:
    def test_the_file_is_read_on_a_worker(self, window, tmp_path, monkeypatch):
        from PySide6.QtWidgets import QApplication

        from mediabrowser.core import library, store
        from mediabrowser.gui.main_window import MainWindow
        from tests.test_chapters_dialog import pump

        root = tmp_path / "Lantern Field"
        data = store.default_library(str(root))
        video = _video(root / "Live" / "One.mkv", "One")
        video["chapter_origin"] = "edited"
        data["videos"] = {"a": video}
        store.save_library(data)
        window.show_libraries([str(root)])
        window.open_video("a")
        release = threading.Event()

        def original_chapters(video, minimum):
            release.wait(30)     # from a share that has stalled
            return [{"index": 0, "title": None, "start": 0.0, "end": 200.0,
                     "source": "file"}]

        monkeypatch.setattr(library, "original_chapters", original_chapters)
        monkeypatch.setattr(MainWindow, "_ask", lambda self, *a: True)
        start = time.monotonic()
        try:
            window.reset_chapters()
            assert time.monotonic() - start < 1
            assert window.data["videos"]["a"]["chapter_origin"] == "edited"
            release.set()
            assert pump(QApplication.instance(),
                        lambda: "chapter_origin" not in window.data["videos"]["a"])
        finally:
            release.set()


class TestLocate:
    @pytest.fixture
    def moved(self, tmp_path, monkeypatch):
        from mediabrowser.core import config, store

        monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
        monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "data" / "libraries")
        monkeypatch.setattr(config, "ARTWORK_DIR", tmp_path / "data" / "artwork")
        old, new = tmp_path / "Old" / "Glass Harbor", tmp_path / "New" / "Glass Harbor"
        data = store.default_library(str(old))
        data["videos"] = {}
        for name in ("One", "Two", "Three"):
            video = _video(new / "Live" / f"{name}.mkv", name)
            video["path"] = str(old / "Live" / f"{name}.mkv")
            data["videos"][store.make_video_id("file", video["path"])] = video
        store.save_library(data)
        return str(old), str(new)

    def test_the_new_ids_are_worked_out_before_the_store_is_locked(self, moved, monkeypatch):
        from mediabrowser.core import library, store

        real = store.make_video_id
        held = []

        def make_video_id(*args):
            held.append(store._lock._is_owned())
            return real(*args)

        monkeypatch.setattr(store, "make_video_id", make_video_id)
        old, new = moved
        library.relocate(old, new)
        assert held and not any(held)
        assert len(store.load_library_for_root(new)["videos"]) == 3

    def test_cancelled_nothing_moves(self, moved):
        from mediabrowser.core import library, store
        from mediabrowser.core.scanner import ScanCancelled

        old, new = moved
        cancel = threading.Event()
        cancel.set()
        with pytest.raises(ScanCancelled):
            library.relocate(old, new, cancel)
        assert store.has_library(old) and not store.has_library(new)


MOUNTINFO = """\
22 1 8:2 / / rw,relatime shared:1 - ext4 /dev/sda2 rw
45 22 0:41 / /mnt/nas rw,relatime shared:30 - cifs //nas/media rw,vers=3.1.1
46 22 0:42 / /run/user/1000/gvfs rw,nosuid shared:31 - fuse.gvfsd-fuse gvfsd-fuse rw
47 22 0:43 / /media/usb\\040stick rw shared:32 - fuseblk /dev/sdb1 rw
48 22 0:44 / /srv/nfs rw shared:33 - nfs4 host:/x rw
"""


class TestStartFolders:
    def test_which_folders_are_on_a_share(self):
        from mediabrowser.core import disk

        assert disk.remote("/mnt/nas/Glass Harbor", MOUNTINFO)
        assert disk.remote("/run/user/1000/gvfs/smb-share:server=nas/x", MOUNTINFO)
        assert disk.remote("/srv/nfs", MOUNTINFO)
        assert not disk.remote("/mnt/nasty", MOUNTINFO)
        assert not disk.remote("/home/me/Music", MOUNTINFO)
        assert not disk.remote("/media/usb stick/Concerts", MOUNTINFO)

    def test_a_folder_that_answers(self, tmp_path):
        from mediabrowser.core import disk

        assert disk.ask(tmp_path, 10) == (True, True, True)
        assert disk.ask(tmp_path / "x.txt", 10) == (False, True, False)

    def test_a_folder_that_doesnt_answer_isnt_waited_on(self, tmp_path, monkeypatch):
        from mediabrowser.core import disk

        monkeypatch.setattr(disk, "_ASK", "import time; time.sleep(60)")
        start = time.monotonic()
        assert disk.ask(tmp_path, 0.3) is None
        assert time.monotonic() - start < 3

    def test_a_dialog_on_a_share_that_has_gone_starts_at_home(self, monkeypatch):
        from pathlib import Path

        from mediabrowser.core import disk

        monkeypatch.setattr(disk, "remote", lambda path: True)
        monkeypatch.setattr(disk, "ask", lambda path, timeout: None)
        assert disk.start_folder("/mnt/nas/Exports") == str(Path.home())
        monkeypatch.setattr(disk, "ask", lambda path, timeout: (True, True, True))
        assert disk.start_folder("/mnt/nas/Exports") == "/mnt/nas/Exports"
        monkeypatch.setattr(disk, "remote",
                            lambda path: pytest.fail("a local folder isn't asked"))
        assert disk.start_folder("") == ""


class TestAddNetworkFolder:
    def test_it_opens_without_waiting_for_gio(self, app, window, monkeypatch):
        from mediabrowser.core import network
        from mediabrowser.gui.dialogs.network_dialog import NetworkFolderDialog
        from tests.test_chapters_dialog import pump

        release = threading.Event()

        def known_locations():
            release.wait(30)     # gio waiting on a share that has gone
            return [network.Location(name="Glass Harbor", uri="smb://nas/media",
                                     connected=True)]

        monkeypatch.setattr(network, "known_locations", known_locations)
        start = time.monotonic()
        try:
            dialog = NetworkFolderDialog(window)
            assert time.monotonic() - start < 1
            assert dialog.status.text() == "Looking for connected shares…"
            release.set()
            assert pump(app, lambda: dialog.locations.count() == 1)
            assert dialog.status.text() == ""
        finally:
            release.set()



class TestCovers:
    def test_a_video_on_a_share_that_has_dropped_isnt_marked_as_having_none(
            self, tmp_path, monkeypatch):
        from mediabrowser.core import artwork, config, disk

        monkeypatch.setattr(config, "ARTWORK_DIR", tmp_path / "artwork")
        gone = {"type": "file", "path": str(tmp_path / "nas" / "Live" / "One.mkv"),
                "duration": 100.0}
        assert artwork.find("aaaaaaaaaaaaaaaa", gone) is None
        assert not artwork.is_resolved("aaaaaaaaaaaaaaaa")     # asked again later
        # A file that is there and has none is marked, as before.
        here = tmp_path / "Here.mkv"
        here.write_bytes(b"not a video")
        monkeypatch.setattr(disk, "there", lambda path: True)
        assert artwork.find("bbbbbbbbbbbbbbbb", {"type": "file", "path": str(here),
                                                 "duration": 100.0}) is None
        assert artwork.is_resolved("bbbbbbbbbbbbbbbb")


class TestAScanOfAShareThatHasGone:
    def test_it_fails_without_waiting_in_the_apps_own_process(self, tmp_path, monkeypatch):
        from pathlib import Path

        from mediabrowser.core import disk, library

        root = tmp_path / "nas" / "Glass Harbor"
        monkeypatch.setattr(disk, "remote", lambda path: True)
        monkeypatch.setattr(disk, "_ASK", "import time; time.sleep(60)")
        monkeypatch.setattr(disk, "THERE_SECONDS", 0.3)
        real = Path.resolve

        def resolve(self, strict=False):
            if str(self).startswith(str(root)):
                raise AssertionError("looked at the share in the app's own process")
            return real(self, strict)

        monkeypatch.setattr(Path, "resolve", resolve)
        start = time.monotonic()
        with pytest.raises(library.LibraryUnavailable):
            library.rescan(str(root))
        assert time.monotonic() - start < 3
