# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Whether a folder is on a network share, and whether it answers - asked so
that nothing waits on a share that has gone.

Which mount a path is on is read from /proc/self/mountinfo, which the kernel
answers itself: it never waits on a share. A folder on a network share (SMB,
NFS, or FUSE: gvfs, sshfs, rclone, kio-fuse) is asked whether it's there by a
Python of its own, which is ended if it doesn't answer in time: a thread
waiting on a share that has gone can't be, and would keep the app from
closing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time

from . import procs

# How long a remembered folder on a network share is given to answer before
# a file dialog starts somewhere else.
START_SECONDS = 1.0

# Filesystems that reach over the network, or through a program (FUSE) that
# may: a look at them can wait. fuseblk is a local disk through FUSE (NTFS).
_REMOTE = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "9p", "ceph", "glusterfs", "afs",
           "davfs", "ncpfs", "autofs", "fuse"}

# A stat or a listing of a share whose server has just gone is answered from
# what the kernel remembers of it (NFS and SMB alike, seen Nov 2026); the
# space on it (statvfs) is asked of the server every time. So the share is
# asked that first, and the look waits on the server, as it should.
_ASK = """\
import json, os, sys
path = sys.argv[1]
try:
    os.statvfs(path if os.path.lexists(path) else os.path.dirname(path))
except OSError:
    pass
print(json.dumps([os.path.isdir(path), os.path.isdir(os.path.dirname(path)),
                  os.path.exists(path)]))
"""


def _unescape(field: str) -> str:
    # mountinfo writes a space, tab, newline and backslash as octal escapes.
    return (field.replace("\\040", " ").replace("\\011", "\t").replace("\\012", "\n")
            .replace("\\134", "\\"))


def _mounts(text: str) -> list[tuple[str, str]]:
    """(mount point, filesystem type) for each line of a mountinfo."""
    found = []
    for line in text.splitlines():
        fields = line.split(" ")
        try:
            dash = fields.index("-")
        except ValueError:
            continue
        if len(fields) > dash + 1 and len(fields) > 4:
            found.append((_unescape(fields[4]), fields[dash + 1]))
    return found


def remote(path, mountinfo: str | None = None) -> bool:
    """Whether `path` is on a network share (or a FUSE one): by the mount
    it is under, read from the kernel's table, never from the disk."""
    if mountinfo is None:
        try:
            with open("/proc/self/mountinfo", encoding="utf-8", errors="replace") as handle:
                mountinfo = handle.read()
        except OSError:
            return False
    path = os.path.normpath(os.path.abspath(str(path)))
    best, kind = "", ""
    for point, fstype in _mounts(mountinfo):
        if (path == point or path.startswith(point.rstrip("/") + "/")) and len(point) >= len(best):
            best, kind = point, fstype
    family = kind.split(".", 1)[0]
    return kind != "fuseblk" and (kind in _REMOTE or family in _REMOTE)


def ask(path, timeout: float) -> tuple[bool, bool, bool] | None:
    """(whether `path` is a folder, whether its parent is, whether it's
    there at all), asked without waiting on the share; None when it didn't
    answer in `timeout` seconds."""
    try:
        done = procs.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", _ASK, str(path)],
                         capture_output=True, text=True, timeout=timeout,
                         stdin=subprocess.DEVNULL, env={})
        is_dir, parent_is_dir, there = json.loads(done.stdout)
        return bool(is_dir), bool(parent_is_dir), bool(there)
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def start_folder(folder) -> str:
    """Where a file dialog that would start in `folder` starts. The dialog
    looks at its start folder as it opens, on the GUI thread: one on a share
    that has gone - an export folder remembered from before - would freeze
    the window. So one on a network share is asked first (ask), and if it
    doesn't answer in START_SECONDS, or isn't a folder, the dialog starts in
    the home folder instead. A folder on a local disk is left as it is."""
    folder = str(folder or "")
    if not folder or not remote(folder):
        return folder
    found = ask(folder, START_SECONDS)
    if found is None or not found[0]:
        return os.path.expanduser("~")
    return folder


# How long a video on a network share is given to say it's there.
THERE_SECONDS = 10.0


def there(path) -> bool:
    """Whether `path` is there - for a path on a network share, asked as
    `ask` does, and False if the share doesn't answer."""
    if not remote(path):
        return os.path.exists(path)
    found = ask(path, THERE_SECONDS)
    return found is not None and found[2]


def is_folder(path, timeout: float | None = None) -> bool:
    """Whether `path` is a folder - for one on a network share, asked as `ask`
    does, and False if the share doesn't answer in `timeout` seconds: so a
    scan, say, of a share that has gone fails at once rather than waiting
    in the app's own process, where nothing could end the wait."""
    if not remote(path):
        return os.path.isdir(path)
    found = ask(path, THERE_SECONDS if timeout is None else timeout)
    return found is not None and found[0]


# --- work on a share that stops answering ------------------------------------------
#
# A look at a share that has gone is asked in a Python of its own, and ended
# (ask). Work that has to run in the app's own process - a scan's walk, the
# audio measured for Identify and Detect Chapters, an export - can't be: on a
# hard NFS mount the kernel goes on answering from what it remembers of the
# folder for minutes after its server has gone (seen on CachyOS and Fedora,
# Nov 2026), so the look says it's there, and the first file looked at then
# waits for good. So such work is watched (watched): when it has made no
# progress for STALL_SECONDS, what it is on is asked in a Python of its own
# (answers); if that doesn't answer in ASK_SECONDS, the share has gone, and
# the work is let go of - its stop set, so that nothing it finds later is
# kept and any program it runs is ended - and ShareGone raised. Work that is
# moving along, however long it takes, is never asked; nor is a share that
# answers when asked, however slow the work on it.

# How long work on a network share may go without progress before it is asked
# whether it's still there.
STALL_SECONDS = 10.0
# How long it is given to answer then: a share that's there answers in a
# fraction of a second.
ASK_SECONDS = 3.0
# How often watched work is checked on.
WATCH_SECONDS = 0.2

# Errors that are a share that has gone saying so (a soft mount's timeout).
_GONE_ERRORS = "EIO EHOSTDOWN EHOSTUNREACH ENETDOWN ENETUNREACH ETIMEDOUT ENOTCONN " \
               "ECONNABORTED ECONNRESET ESTALE"

# What is asked of the item the work is on: the space on its share (statvfs,
# which the server answers itself), whatever the work itself would have
# asked of it, and a read of a file from the server itself (O_DIRECT, past
# what the kernel remembers - which a stat or a listing on NFS may not get
# past). A folder's first file is read. An answer that the item
# isn't there is an answer: only no answer, or a share's own error, is gone.
_ANSWERS = """\
import errno, mmap, os, stat, sys
gone = {getattr(errno, name) for name in sys.argv[2].split() if hasattr(errno, name)}
def read(path):
    buf = mmap.mmap(-1, 4096)
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECT", 0))
    except OSError as error:
        if error.errno != errno.EINVAL:
            raise
        fd = os.open(path, os.O_RDONLY)
    try:
        try:
            os.preadv(fd, [buf], 0)
        except OSError as error:
            if error.errno != errno.EINVAL:
                raise
            os.pread(fd, 1, 0)
    finally:
        os.close(fd)
try:
    path = sys.argv[1]
    os.statvfs(path)
    mode = os.stat(path).st_mode
    if stat.S_ISREG(mode):
        read(path)
    elif stat.S_ISDIR(mode):
        for name in sorted(os.listdir(path))[:20]:
            inside = os.path.join(path, name)
            if stat.S_ISREG(os.stat(inside).st_mode):
                read(inside)
                break
except OSError as error:
    if error.errno in gone:
        print("gone")
        raise SystemExit
print("answered")
"""


def answers(path, timeout: float = ASK_SECONDS) -> bool:
    """Whether the share `path` is on answers for it within `timeout`, asked
    in a Python of its own (see _ANSWERS)."""
    try:
        done = procs.run([sys.executable, "-I", "-S", "-X", "utf8", "-c", _ANSWERS, str(path),
                          _GONE_ERRORS],
                         capture_output=True, text=True, timeout=timeout,
                         stdin=subprocess.DEVNULL, env={})
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.stdout.strip() == "answered"


class ShareGone(Exception):
    """Watched work stopped answering, and so did its share when asked."""

    def __init__(self, path) -> None:
        self.path = str(path)
        super().__init__(f"{self.path} isn't answering: the network share it's on has gone")


class Watch:
    """The progress of watched work: `beat` whenever it moves on, naming
    what it is about to look at."""

    def __init__(self) -> None:
        self.at = time.monotonic()
        self.item: str | None = None

    def beat(self, item=None) -> None:
        if item is not None:
            self.item = str(item)
        self.at = time.monotonic()


class Stop:
    """Watched work's own cancel: set when the caller's `cancel` is, or when
    its share has gone. As a threading.Event to what is handed it."""

    def __init__(self, cancel=None) -> None:
        self._cancel = cancel
        self._gone = threading.Event()

    def is_set(self) -> bool:
        return self._gone.is_set() or (self._cancel is not None and self._cancel.is_set())

    def set(self) -> None:
        self._gone.set()

    def wait(self, timeout: float | None = None) -> bool:
        end = None if timeout is None else time.monotonic() + timeout
        while not self.is_set():
            left = WATCH_SECONDS if end is None else min(WATCH_SECONDS, end - time.monotonic())
            if left <= 0:
                return False
            self._gone.wait(left)
        return True


def watched(path, work, cancel=None):
    """work(watch, stop), for work on `path` that must look at it in this
    process: its result, or what it raised. On a network share it runs on a
    thread of its own, watched; ShareGone is raised once it has made no
    progress for STALL_SECONDS and the item it is on hasn't answered in
    ASK_SECONDS. That thread is then left to it: `stop` is set, so the work
    keeps and saves nothing it finds should the share answer after all.
    `stop` stands for `cancel` to the work, and `watch` takes its beats."""
    watch, stop = Watch(), Stop(cancel)
    if not remote(path):
        return work(watch, stop)
    from . import outbound

    purpose = outbound.current_purpose()
    outcome: dict = {}
    done = threading.Event()

    def run() -> None:
        try:
            with outbound.purpose(purpose):
                outcome["result"] = work(watch, stop)
        except BaseException as error:  # noqa: BLE001 - raised again by the caller
            outcome["error"] = error
        finally:
            done.set()

    threading.Thread(target=run, daemon=True, name="mediabrowser-watched").start()
    while not done.wait(WATCH_SECONDS):
        if time.monotonic() - watch.at < STALL_SECONDS:
            continue
        item = watch.item or str(path)
        if not remote(item) or answers(item, ASK_SECONDS) or done.is_set():
            watch.beat()     # slow, not gone: asked again if it stays stuck
            continue
        stop.set()
        raise ShareGone(item)
    if "error" in outcome:
        raise outcome["error"]
    return outcome["result"]
