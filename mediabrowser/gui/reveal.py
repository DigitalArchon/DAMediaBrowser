# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Show a video in the desktop's file manager.

The freedesktop FileManager1 interface opens the folder with the video
itself highlighted, which in a folder of fifty concerts is the difference
between useful and not. Most Linux file managers provide it (Nautilus,
Dolphin, Nemo, Thunar, Caja, PCManFM-Qt); where none does, the folder is
simply opened.

Going over D-Bus also means the file manager is started by the session,
not by this process - so it does not inherit the AppImage's library path.

Nothing here waits. The video's folder isn't looked at - on a share that
has gone that look would freeze the window - and the file manager is asked
without waiting for its answer, which can take 25 seconds (a file manager
that is starting, or is itself waiting on the share); if it can't show the
video, the folder is opened instead.
"""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices

from mediabrowser.core import folders, hostenv

# The file manager's answers still to come: their watchers are kept until then.
_waiting: set = set()


def _open_folder(folder: Path) -> None:
    # Started with the environment it would have had anyway (hostenv), not the app's.
    address = QUrl.fromLocalFile(str(folder))
    if hostenv.open_with_desktop(address.toString()) is None:
        QDesktopServices.openUrl(address)


def _show_items(item: Path, otherwise) -> bool:
    """Ask the file manager to show `item`, not waiting for it: `otherwise()` is
    called if it says no. False if there's no file manager to ask."""
    try:
        from PySide6.QtDBus import QDBusConnection, QDBusMessage, QDBusPendingCallWatcher
    except ImportError:
        return False
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        return False
    message = QDBusMessage.createMethodCall(
        "org.freedesktop.FileManager1",
        "/org/freedesktop/FileManager1",
        "org.freedesktop.FileManager1",
        "ShowItems",
    )
    message.setArguments([[QUrl.fromLocalFile(str(item)).toString()], ""])
    watcher = QDBusPendingCallWatcher(bus.asyncCall(message))
    _waiting.add(watcher)

    def answered(done) -> None:
        _waiting.discard(watcher)
        if done.isError():
            otherwise()
        done.deleteLater()

    watcher.finished.connect(answered)
    return True


def show_in_file_manager(video) -> bool:
    """Open the folder holding `video`, highlighting it where the file
    manager can."""
    folder, item = folders.reveal_target(video)
    folder, item = Path(folder), Path(item)
    if not _show_items(item, lambda: _open_folder(folder)):
        _open_folder(folder)
    return True
