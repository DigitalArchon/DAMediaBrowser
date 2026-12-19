# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Work on a place someone chose - an export written there, a catalog read from
there - done off the GUI thread, the window waiting in a loop of its own.

The place may be on a network share, and a look at one that has gone can wait
for a minute, or for good: done on the GUI thread, that is a frozen window. So
the work runs on a thread of its own, and the window waits for it in an event
loop of its own. A moment's work shows nothing; anything longer says what it is
waiting for, with a Cancel that gives the window back at once.

Work cancelled that hasn't stopped - stuck on a share that has gone, where
nothing can end it - is let go of. Its `cancel` is set, so a write checks it
before its file is put in place (atomic.CalledOff) and lands nothing should the
share answer later; and nothing it returns is used. As SealedLore's
gui/user_files.off_the_window.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import TypeVar

from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtWidgets import QProgressDialog

T = TypeVar("T")

# How long the work goes before the window says what it is waiting for.
SHOW_AFTER_MS = 400
# How often the loop looks whether the work is done.
POLL_MS = 20


class Cancelled(Exception):
    """Cancel was pressed: the work was let go of, and nothing it does is used."""


class Busy(Exception):
    """Another piece of work is already waited for (one at a time: the window's
    own loop could otherwise start a second from under the first)."""


_running = False


def run(parent, title: str, words: str, work: Callable[[threading.Event], T]) -> T:
    """`work(cancel)` on a thread of its own, the window waiting meanwhile in a
    loop of its own; what `work` returned, or what it raised. After
    SHOW_AFTER_MS a progress dialog titled `title` says `words`, with Cancel:
    Cancelled is raised at once, `cancel` set and the thread let go of. Work
    that finished before Cancel was pressed is taken as it is: what it wrote,
    it wrote."""
    global _running
    if _running:
        raise Busy("Another save or read is still under way.")
    _running = True
    cancel = threading.Event()
    done = threading.Event()
    outcome: dict = {}

    def body() -> None:
        try:
            outcome["value"] = work(cancel)
        except BaseException as error:  # noqa: BLE001 - raised again on the GUI thread
            outcome["error"] = error
        finally:
            done.set()

    try:
        threading.Thread(target=body, daemon=True, name="mediabrowser-user-file").start()
        if not done.wait(0.05):     # most are over at once: no loop, no dialog
            _wait(parent, title, words, cancel, done)
    finally:
        _running = False
    if not done.is_set():
        raise Cancelled()           # let go of: whatever it does from here is no one's
    if "error" in outcome:
        if cancel.is_set():
            raise Cancelled() from outcome["error"]
        raise outcome["error"]
    return outcome.get("value")


def _wait(parent, title: str, words: str, cancel: threading.Event,
          done: threading.Event) -> None:
    progress = QProgressDialog(words, "Cancel", 0, 0, parent)
    progress.setWindowTitle(title)
    progress.setWindowModality(Qt.WindowModal)
    progress.setMinimumDuration(10**9)  # shown by its own timer, below, and no other
    progress.setMinimumWidth(420)
    loop = QEventLoop()

    def cancelled() -> None:
        cancel.set()
        loop.quit()

    progress.canceled.connect(cancelled)
    poll = QTimer(progress)
    poll.setInterval(POLL_MS)
    poll.timeout.connect(lambda: done.is_set() and loop.quit())
    show = QTimer(progress)
    show.setSingleShot(True)
    show.timeout.connect(progress.show)
    show.start(SHOW_AFTER_MS)
    poll.start()
    loop.exec()
    poll.stop()
    show.stop()
    progress.canceled.disconnect(cancelled)
    progress.hide()
    progress.deleteLater()
