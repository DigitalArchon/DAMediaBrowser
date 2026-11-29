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

from . import procs

# How long a remembered folder on a network share is given to answer before
# a file dialog starts somewhere else.
START_SECONDS = 1.0

# Filesystems that reach over the network, or through a program (FUSE) that
# may: a look at them can wait. fuseblk is a local disk through FUSE (NTFS).
_REMOTE = {"cifs", "smb3", "smbfs", "nfs", "nfs4", "9p", "ceph", "glusterfs", "afs",
           "davfs", "ncpfs", "autofs", "fuse"}

_ASK = """\
import json, os, sys
path = sys.argv[1]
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
