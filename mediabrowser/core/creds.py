# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Secrets in the OS keyring: the Secret Service on Linux (GNOME Keyring,
KWallet), reached over D-Bus. There is no fallback to a file: without a
keyring, a secret can only come from the environment.

A keyring that is locked asks for its password, and waits for the answer -
for good when there is nobody there to give it: no prompt shown (an
autologin session, a desktop whose keyring isn't its own), or a prompt
nobody sees. So the keyring is asked on a thread of its own, one call at a
time, and a call it hasn't answered in ANSWER_SECONDS fails as a locked
keyring does: the app goes on as if no key were kept. While a call that went
unanswered is still waiting, the calls after it fail at once rather than
wait behind it; once the keyring answers (its password given), it is asked
again as before.
"""

from __future__ import annotations

import queue
import threading

import keyring
from keyring.errors import PasswordDeleteError

from . import config

SERVICE = config.APP_NAME

ANSWER_SECONDS = 2.0


class NotAnswering(Exception):
    """The keyring didn't answer in time."""

    def __init__(self):
        super().__init__(
            f"The keyring didn't answer in {ANSWER_SECONDS:g} seconds. It may be locked, "
            "waiting for its password.")


class _Call:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args
        self.done = threading.Event()
        self.value = self.error = None
        self.given_up = False


_calls: queue.Queue = queue.Queue()
_lock = threading.Lock()
_asker: threading.Thread | None = None
_current: _Call | None = None


def _ask_the_keyring() -> None:
    global _current
    while True:
        call = _calls.get()
        with _lock:
            if call.given_up:
                continue        # its caller has gone on without it: not done late
            _current = call
        try:
            call.value = call.fn(*call.args)
        except BaseException as error:  # noqa: BLE001 - handed to the caller
            call.error = error
        with _lock:
            _current = None
        call.done.set()


def _call(fn, *args):
    """fn(*args) on the keyring's own thread; NotAnswering if it hasn't
    answered in ANSWER_SECONDS, or a call before it is still waiting."""
    global _asker
    call = _Call(fn, args)
    with _lock:
        if _current is not None and _current.given_up:
            raise NotAnswering()
        if _asker is None or not _asker.is_alive():
            _asker = threading.Thread(target=_ask_the_keyring, daemon=True,
                                      name="mediabrowser-keyring")
            _asker.start()
        _calls.put(call)
    if not call.done.wait(ANSWER_SECONDS):
        with _lock:
            call.given_up = True
        if not call.done.is_set():
            raise NotAnswering()
    if call.error is not None:
        raise call.error
    return call.value


def backend_error() -> str | None:
    """What's wrong, in words, when there's no keyring to keep secrets in."""
    try:
        backend = _call(keyring.get_keyring)
    except Exception as e:  # noqa: BLE001 - any backend failure is reportable
        return f"The keyring can't be reached: {e}"
    if getattr(backend, "priority", 0) < 1:
        return (
            "There's no keyring to keep it in. Install and unlock a Secret "
            "Service provider such as GNOME Keyring or KWallet."
        )
    return None


def get_secret(name: str) -> str | None:
    return _call(lambda: keyring.get_password(SERVICE, name))


def set_secret(name: str, value: str) -> None:
    _call(lambda: keyring.set_password(SERVICE, name, value))


def _delete(name: str) -> None:
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        pass


def delete_secret(name: str) -> None:
    _call(_delete, name)
