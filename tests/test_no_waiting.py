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
