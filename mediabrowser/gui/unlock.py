# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Unlocking a locked keyring for the window whose button needs a key.

A window opening never asks the keyring to unlock: it only asks whether it is
locked (creds), which raises nothing. Its prompt for the password is raised by
what the user does that needs a key - Settings' Unlock…, or a button that sends
to the AI (Ask AI, Just Figure It Out, Read the Menu, Romanise, Identify's
Start) - and only once: a second press while it is up waits for the same one.
The prompt is raised on the keyring's own thread, nobody waiting for it
(creds.unlock), and its answer, which comes on that thread, is carried here to
the window's thread as `answered`.
"""

from __future__ import annotations

import shiboken6
from PySide6.QtCore import QObject, Signal, Slot

from mediabrowser.core import creds


def asked(what: str) -> str:
    return (f"The keyring is locked, so the AI's key can't be read: enter its password "
            f"where your desktop asks for it, then press {what} again.")


def waiting(what: str) -> str:
    return (f"The keyring still asks for its password: enter it where your desktop asks "
            f"for it, then press {what} again.")


def unlocked(what: str) -> str:
    return f"The keyring is unlocked and the key read: press {what} to go on."


def stayed_locked(what: str) -> str:
    return (f"The keyring stayed locked: its password wasn't given. {what} asks for it "
            f"again.")


class Unlocker(QObject):
    """creds.unlock for one window. `answered(unlocked)` is emitted on the
    window's thread once the prompt is answered: the password given (the keys
    can be read now) or the prompt cancelled. Not at all once the window has
    gone."""

    answered = Signal(bool)
    _heard = Signal(bool)       # from the keyring's thread, queued to this one's

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._heard.connect(self._deliver)

    def ask(self) -> str:
        """The prompt raised (creds.ASKED), one already up waited for
        (creds.WAITING), or none needed (creds.OPEN_ALREADY: no answer follows)."""
        return creds.unlock(self._told)

    def _told(self, unlocked_now: bool) -> None:
        """On the keyring's thread."""
        if shiboken6.isValid(self):
            try:
                self._heard.emit(unlocked_now)
            except RuntimeError:    # deleted meanwhile
                pass

    @Slot(bool)
    def _deliver(self, unlocked_now: bool) -> None:
        self.answered.emit(unlocked_now)
