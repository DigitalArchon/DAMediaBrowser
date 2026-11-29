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

A locked keyring is asked to unlock only for something the user did that
needs a key (`unlock`: Settings' Unlock… and Save, a button that sends to the
AI) - never for a window opening, which only asks whether it is locked. Its
unlock prompt is the desktop keyring's, not the app's: it stays up after the
app has given up on it, and after the app has quit, and each call that asks
while it's locked queues another - KDE Wallet showed them one after another,
14 after 12 starts of an app that read its keys as it started. Nor can a
prompt be taken back: Prompt.Dismiss leaves KDE's dialog up, and closes
GNOME Keyring 50's by bringing its whole daemon down (seen live, Nov 2026).
So whether the keyring is locked is found first, without unlocking it (the
collection's Locked property, which raises no prompt), and a call that may
not unlock it fails at once (Locked), where until Nov 2026 the window's
network status raised a prompt at every start. While one prompt waits for
its password, the calls after it fail at once (Unlocking): never a second.

**Unlock** (`unlock`: Settings' Unlock…, and a button that sends to the AI while
the key can't be read): the prompt raised on the keyring's thread with nobody
waiting for it, so the window's thread never does, and `answered` told once it
is answered (the password given, or the prompt cancelled): the keys are read
then. One already up is waited for instead of raising a second (from
SealedLore's keychain.unlock, Nov 2026).
"""

from __future__ import annotations

import queue
import threading
import time

import keyring
from keyring.errors import PasswordDeleteError

from . import config

SERVICE = config.APP_NAME

ANSWER_SECONDS = 2.0

LOCKED_SAID = ("The keyring is locked, so the keys saved in it can't be read until "
               "it's unlocked: Unlock… in Settings → AI asks for its password, and so "
               "does a button that sends to the AI.")


class NotAnswering(Exception):
    """The keyring didn't answer in time."""

    def __init__(self):
        super().__init__(
            f"The keyring didn't answer in {ANSWER_SECONDS:g} seconds. It may be locked, "
            "waiting for its password.")


class Unlocking(NotAnswering):
    """The keyring is locked, and its prompt for the password, raised by a
    call that might unlock it, hasn't been answered yet."""

    def __init__(self):
        Exception.__init__(
            self, "The keyring is locked and asks for its password. Unlock it, "
            "then try again.")


class Locked(Exception):
    """The keyring is locked, and nothing the user did needed it unlocked: it
    wasn't asked to (no prompt), and nothing was read, stored or removed."""

    def __init__(self):
        super().__init__(LOCKED_SAID)


class _Call:
    def __init__(self, fn, args):
        self.fn, self.args = fn, args
        self.done = threading.Event()
        self.value = self.error = None
        self.given_up = False
        self.unlocking = False  # it found the keyring locked, and asked it to unlock
        # Made though nobody waits for it (unlock), and told when answered:
        # called on the keyring's thread with whether it is unlocked now.
        self.keep = False
        self.answered: list = []


_calls: queue.Queue = queue.Queue()
_lock = threading.Lock()
_asker: threading.Thread | None = None
_current: _Call | None = None


def _ask_the_keyring() -> None:
    global _current
    while True:
        call = _calls.get()
        with _lock:
            if call.given_up and not call.keep:
                continue        # its caller has gone on without it: not done late
            _current = call
        try:
            call.value = call.fn(*call.args)
        except BaseException as error:  # noqa: BLE001 - handed to the caller
            call.error = error
        with _lock:
            _current = None
            told = list(call.answered)
        call.done.set()
        if told:
            # Whether it is unlocked now: asked again without unlocking it (a
            # prompt cancelled leaves it locked).
            try:
                state = _state(keyring.get_keyring())
            except Exception:  # noqa: BLE001 - as if still locked
                state = LOCKED
            _seen[:] = [state, time.monotonic()]
            for answered in told:
                try:
                    answered(state != LOCKED)
                except Exception:  # noqa: BLE001 - never this thread's end
                    pass


def _call(fn, *args):
    """fn(*args) on the keyring's own thread; NotAnswering if it hasn't
    answered in ANSWER_SECONDS, or a call before it is still waiting."""
    global _asker
    call = _Call(fn, args)
    with _lock:
        if _current is not None and _current.given_up:
            raise _unanswered(_current)
        if _asker is None or not _asker.is_alive():
            _asker = threading.Thread(target=_ask_the_keyring, daemon=True,
                                      name="mediabrowser-keyring")
            _asker.start()
        _calls.put(call)
    if not call.done.wait(ANSWER_SECONDS):
        with _lock:
            call.given_up = True
        if not call.done.is_set():
            raise _unanswered(call)
    if call.error is not None:
        raise call.error
    return call.value


def _unanswered(call: _Call) -> NotAnswering:
    return Unlocking() if call.unlocking else NotAnswering()


# What the Secret Service collection the keys are kept in was found to be (_state).
OPEN, LOCKED, NONE, UNKNOWN = "open", "locked", "none", "unknown"
DEFAULT_COLLECTION = "/org/freedesktop/secrets/aliases/default"
# keyring's backends that keep secrets in a Secret Service collection (KWallet's:
# the same wallet, which KDE's ksecretd serves as one)
_SECRET_SERVICE = ("keyring.backends.SecretService", "keyring.backends.libsecret",
                   "keyring.backends.kwallet")


def _collection_of(backend) -> str | None:
    """The Secret Service collection `backend` keeps secrets in (a chain of
    backends: the first of them that does), or None for one that keeps none
    there."""
    for one in getattr(backend, "backends", None) or [backend]:
        if type(one).__module__ in _SECRET_SERVICE:
            return getattr(one, "preferred_collection", None) or DEFAULT_COLLECTION
    return None


def _state(backend) -> str:
    """Whether the collection `backend` keeps secrets in is OPEN or LOCKED, or
    NONE when there's none (keyring would make one, asking for a password for
    it), found without unlocking it: its Locked property, which neither KDE
    Wallet nor GNOME Keyring raises a prompt for. UNKNOWN for a backend that
    keeps nothing in the Secret Service, or one that can't be asked: its own
    call says why."""
    path = _collection_of(backend)
    if path is None:
        return UNKNOWN
    try:
        import secretstorage
        from secretstorage.exceptions import ItemNotFoundException
    except ImportError:
        return UNKNOWN
    try:
        bus = secretstorage.dbus_init()
    except Exception:  # noqa: BLE001 - no session bus: the backend's call says so
        return UNKNOWN
    try:
        return LOCKED if secretstorage.Collection(bus, path).is_locked() else OPEN
    except ItemNotFoundException:
        return NONE
    except Exception:  # noqa: BLE001 - not answering: the backend's call says so
        return UNKNOWN
    finally:
        bus.close()


_seen = [UNKNOWN, float("-inf")]  # what _state last found, and when


def _may_ask(unlock: bool, making: bool = False) -> str:
    """On the keyring's thread, before a call that would unlock a locked
    keyring: what its collection was found to be. Raises Locked when it is
    locked (or, `making` an entry, not there yet: making one asks for a
    password too) and the call may not unlock it; marks the call as unlocking
    when it may."""
    state = _state(keyring.get_keyring())
    _seen[:] = [state, time.monotonic()]
    if state == LOCKED or (state == NONE and making):
        if not unlock:
            raise Locked()
        with _lock:
            if _current is not None:
                _current.unlocking = True
    return state


def _look():
    """On the keyring's thread: the backend, and whether it is locked."""
    backend = keyring.get_keyring()
    if getattr(backend, "priority", 0) < 1:
        return backend, UNKNOWN
    state = _state(backend)
    _seen[:] = [state, time.monotonic()]
    return backend, state


def backend_error() -> str | None:
    """What's wrong, in words, when there's no keyring to keep secrets in, or
    it is locked."""
    try:
        backend, state = _call(_look)
    except Exception as e:  # noqa: BLE001 - any backend failure is reportable
        return str(e) if isinstance(e, Unlocking) else f"The keyring can't be reached: {e}"
    if getattr(backend, "priority", 0) < 1:
        return (
            "There's no keyring to keep it in. Install and unlock a Secret "
            "Service provider such as GNOME Keyring or KWallet."
        )
    return LOCKED_SAID if state == LOCKED else None


def found_locked() -> bool:
    """Whether the keyring was locked when last looked at, or asks for its
    password now (asks nothing)."""
    with _lock:
        if _current is not None and _current.unlocking:
            return True
    return _seen[0] == LOCKED


ASKED, WAITING, OPEN_ALREADY = "asked", "waiting", "open"
_unlocking: _Call | None = None     # the last unlock's call
# The entry read to unlock the keyring: reading any of its entries makes the
# backend unlock the collection first, raising the desktop's prompt.
UNLOCK_WITH = "nanogpt-api-key"


def unlock(answered) -> str:
    """Unlock, the user's own doing: the keyring asked to unlock on its own
    thread, raising its prompt for the password, with nobody waiting for it
    (never the window's thread). `answered(unlocked)` is called on the keyring's
    thread once the prompt is answered: unlocked, or cancelled. WAITING when a
    prompt is up already (its answer is told too, and no second is raised),
    OPEN_ALREADY when it wasn't found locked (the keys can be read now:
    `answered` isn't called), else ASKED."""
    global _asker, _unlocking
    with _lock:
        if _unlocking is not None and not _unlocking.done.is_set():
            _told_once(_unlocking, answered)        # pressed again
            return WAITING
        if _current is not None and (_current.unlocking or _current.given_up):
            _told_once(_current, answered)
            return WAITING
        if _seen[0] != LOCKED:
            return OPEN_ALREADY
        call = _unlocking = _Call(_unlock_now, ())
        # Nobody waits for it: the calls after it fail at once while its prompt
        # is up (Unlocking), as after any call given up on.
        call.given_up = call.keep = True
        call.answered.append(answered)
        if _asker is None or not _asker.is_alive():
            _asker = threading.Thread(target=_ask_the_keyring, daemon=True,
                                      name="mediabrowser-keyring")
            _asker.start()
        _calls.put(call)
    return ASKED


def _told_once(call: _Call, answered) -> None:
    """`answered` told of `call`'s answer, once however often it is pressed."""
    if answered not in call.answered:
        call.answered.append(answered)


def _unlock_now() -> None:
    """On the keyring's thread: the collection the keys are kept in asked to
    unlock, if it is locked - an entry read, which the backend unlocks it for
    (the prompt, waited for)."""
    if _may_ask(True) != LOCKED:
        return
    keyring.get_password(SERVICE, UNLOCK_WITH)


def unlocking() -> bool:
    """Whether a prompt for the keyring's password is up now (asks nothing)."""
    with _lock:
        return (_unlocking is not None and not _unlocking.done.is_set()) or (
            _current is not None and _current.unlocking)


def _get(name: str, unlock: bool) -> str | None:
    if _may_ask(unlock) == NONE:
        return None  # nowhere anything is kept yet (none is made to read from)
    return keyring.get_password(SERVICE, name)


def get_secret(name: str, unlock: bool = False) -> str | None:
    """The secret, or None. Raises Locked when the keyring is locked and
    `unlock` (something the user did needs it) isn't given."""
    return _call(_get, name, unlock)


def _set(name: str, value: str, unlock: bool) -> None:
    _may_ask(unlock, making=True)
    keyring.set_password(SERVICE, name, value)


def set_secret(name: str, value: str, unlock: bool = False) -> None:
    _call(_set, name, value, unlock)


def _delete(name: str, unlock: bool) -> None:
    if _may_ask(unlock) == NONE:
        return  # nowhere anything is kept yet
    try:
        keyring.delete_password(SERVICE, name)
    except PasswordDeleteError:
        pass


def delete_secret(name: str, unlock: bool = False) -> None:
    _call(_delete, name, unlock)
