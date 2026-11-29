# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""What the app has sent, where, and how, since it started.

Settings → Privacy says what each service may be sent; this says what it
was sent. Every request that carries anything about the library - a
MusicBrainz search, a cover asked for, a setlist looked up, a question for
the AI - goes on this list as it is made: which service, which address, what
it carried in words, how it travelled (in the clear over https, to a TEE
model attested first, sealed end to end), and whether it went. An attestation
is listed too, though it carries nothing about the videos: it is where
Privacy Mode's checks went.

A request is listed the moment it goes (begin), stamped with that time, as
waiting for its answer; when its answer, failure or Stop comes, the same entry
is updated in its place (finish). One made under a Stop button's event (Stop)
is listed as stopped as soon as Stop is pressed, and stays so whatever comes
after: what came after Stop isn't used, here either. Until 2026-11-29 every
request was listed only once its answer had come, and timed then: one still out
wasn't on the list, and one stopped read as sent, at its late answer's time.

Help → What Was Sent shows it. It is kept in memory only, never written to
disk, and is gone when the app closes: it names the videos, as the requests
did. What the AI was sent is kept as its text, the frames left out.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, replace
from urllib.parse import urlparse

# Enough for a long Identify Library run; the oldest go first.
MAX_ENTRIES = 1000
# What of a request's text is kept for the window: the AI's prompts are a
# few thousand characters, the rest far less.
MAX_CONTENT = 20_000

# How a request travelled.
CLEAR = "clear"         # https: the service, and whoever it passes it to, can read it
TEE = "tee"             # to a TEE model attested first, through a gateway that can read it
SEALED = "sealed"       # sealed end to end: only the attested enclave can read it
CHECK = "check"         # an attestation: nothing about the videos

# What became of it.
SENT = "sent"
WAITING = "waiting"     # on its way, or gone and its answer not in yet
REFUSED = "refused"     # nothing was sent: an address, a check or a switch said no
FAILED = "failed"       # sent, or begun, and the service or the network failed
STOPPED = "stopped"     # Stop was pressed while it was out: it had gone; its answer isn't used
STOPPED_UNSENT = "stopped unsent"   # Stop was pressed before it went: nothing of it was sent

# Their details, said the same wherever a request was stopped.
STOPPED_WHILE_OUT = ("Stop was pressed while it was out: it had gone, and its answer, "
                     "if one comes, isn't used.")
STOPPED_BEFORE = "Stopped before it was sent: nothing of it went."


@dataclass(frozen=True)
class Entry:
    when: float
    service: str        # "MusicBrainz", "Nano-GPT", ...
    host: str
    what: str           # what it carried, in words
    protection: str     # CLEAR, TEE, SEALED or CHECK
    how: str            # how it travelled, in words
    outcome: str        # SENT, REFUSED or FAILED
    detail: str = ""    # why it was refused or failed; what an enclave proved
    purpose: str = ""   # what it was for, as the window doing it said
    content: str = ""   # the text sent, for the AI
    seq: int = 0        # its place in the list since the app started, from 1


_lock = threading.Lock()
_entries: deque = deque(maxlen=MAX_ENTRIES)
_listeners: list = []
_local = threading.local()
_seq = 0                # the last entry's seq
_cleared = 0            # the last seq before the list was last cleared
# The requests begun and not finished: seq -> the Stop (an Event) each was made under.
_open: dict = {}


class Stop(threading.Event):
    """The event behind a Stop button, handed to the work it stops. Set, it also
    lists the requests made under it that are still out as stopped, at once,
    rather than when their answers come (`stopped`)."""

    def set(self) -> None:
        super().set()
        stopped(self)


@contextmanager
def purpose(text: str):
    """Requests made on this thread meanwhile were for `text` ("Detect
    Chapters: Glass Harbor - Live at Copperfield Hall")."""
    stack = getattr(_local, "purposes", None)
    if stack is None:
        stack = _local.purposes = []
    stack.append(text)
    try:
        yield
    finally:
        stack.pop()


def current_purpose() -> str:
    stack = getattr(_local, "purposes", None)
    return stack[-1] if stack else ""


def host_of(url: str) -> str:
    try:
        return urlparse(url).hostname or ""
    except ValueError:
        return ""


def record(service: str, url: str, what: str, protection: str, how: str,
           outcome: str = SENT, detail: str = "", content: str = "") -> Entry:
    """Put one request on the list as it is now, and tell whoever is listening:
    one that went no further than this (refused, stopped before it went), or
    whose outcome is all there is to say."""
    return _list(service, url, what, protection, how, outcome, detail, content)


def _list(service, url, what, protection, how, outcome, detail, content,
          stop=None, opened=False) -> Entry:
    global _seq
    with _lock:
        _seq += 1
        entry = Entry(
            when=time.time(), service=service, host=host_of(url), what=what,
            protection=protection, how=how, outcome=outcome, detail=detail,
            purpose=current_purpose(), content=content[:MAX_CONTENT], seq=_seq,
        )
        _entries.append(entry)
        if opened:
            _open[entry.seq] = stop
        listeners = list(_listeners)
    _tell(listeners, entry)
    return entry


def begin(service: str, url: str, what: str, protection: str, how: str,
          content: str = "", stop=None) -> Entry:
    """List a request as it goes: now, stamped with this moment, as waiting for
    its answer. `finish` it when its answer, failure or refusal comes. `stop`,
    the event the work it is part of is stopped with, if any: a Stop (below) -
    whose answers aren't used once it is set - lists it as stopped when set. Any
    other event (Identify's, whose run finishes the video it is on) changes
    nothing here."""
    return _list(service, url, what, protection, how, WAITING, "", content,
                 stop=stop, opened=True)


def finish(entry: Entry, outcome: str = SENT, detail: str = "",
           how: str | None = None) -> Entry:
    """A request `begin` listed has its answer, failure or refusal: its entry,
    updated in its place - its time still when it went - and whoever is
    listening told again. One Stop was pressed for stays stopped: whatever came
    after isn't used, here either (nothing of it is kept)."""
    with _lock:
        stop = _open.pop(entry.seq, None)
        index, current = _find(entry.seq)
        if current is None:         # the list was cleared since, or it fell off the end
            return replace(entry, outcome=outcome, detail=detail, how=how or entry.how)
        if current.outcome != WAITING:
            return current
        if isinstance(stop, Stop) and stop.is_set() and outcome in (SENT, FAILED):
            updated = replace(current, outcome=STOPPED, detail=STOPPED_WHILE_OUT)
        else:
            updated = replace(current, outcome=outcome, detail=detail,
                              how=how or current.how)
        _entries[index] = updated
        listeners = list(_listeners)
    _tell(listeners, updated)
    return updated


def stopped(stop) -> None:
    """Stop was pressed for `stop`'s work: each request made under it that is
    still out is listed as stopped, now. Its answer, when it comes, isn't used."""
    updates = []
    with _lock:
        for seq in [seq for seq, made_under in _open.items() if made_under is stop]:
            del _open[seq]
            index, current = _find(seq)
            if current is not None and current.outcome == WAITING:
                _entries[index] = replace(current, outcome=STOPPED, detail=STOPPED_WHILE_OUT)
                updates.append(_entries[index])
        listeners = list(_listeners)
    for entry in updates:
        _tell(listeners, entry)


def _find(seq: int):
    """(its index, the entry) on the list, or (None, None). Under _lock."""
    for index in range(len(_entries) - 1, -1, -1):
        if _entries[index].seq == seq:
            return index, _entries[index]
    return None, None


def _tell(listeners, entry: Entry) -> None:
    for listener in listeners:
        try:
            listener(entry)
        except Exception:  # noqa: BLE001 - a window gone must not stop a request
            pass


def entries() -> list[Entry]:
    with _lock:
        return list(_entries)


def clear() -> None:
    global _cleared
    with _lock:
        _entries.clear()
        _open.clear()
        _cleared = _seq


def cleared_through() -> int:
    """The last seq the list held when it was last cleared: a window told of
    an entry at or before it, late, shows it no more."""
    with _lock:
        return _cleared


def add_listener(listener) -> None:
    """`listener(entry)` is called from whichever thread made the request, or
    pressed its Stop: once as it is listed, and again with each update of it (the
    same seq)."""
    with _lock:
        _listeners.append(listener)


def remove_listener(listener) -> None:
    with _lock:
        if listener in _listeners:
            _listeners.remove(listener)


def text_of(messages) -> tuple[str, int]:
    """(the text of chat messages, how many pictures were among them), for the
    list: the words as they were sent, each picture as a placeholder."""
    parts, pictures = [], 0
    for message in messages or []:
        content = message.get("content") if isinstance(message, dict) else None
        role = message.get("role", "") if isinstance(message, dict) else ""
        if isinstance(content, str):
            parts.append(f"[{role}]\n{content}")
            continue
        words = []
        for part in content or []:
            if not isinstance(part, dict):
                continue
            if part.get("type") == "image_url":
                pictures += 1
                words.append("(a frame of the video)")
            elif part.get("type") == "text":
                words.append(str(part.get("text") or ""))
        parts.append(f"[{role}]\n" + "\n".join(words))
    return "\n\n".join(parts), pictures
