# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Programs the app runs (ffmpeg, ffprobe, gio), ended when they take too long -
and not waited for after.

subprocess.run's timeout kills the program, then waits for it to go, with no
limit. A program that is waiting on a network share whose server has gone
(over FUSE: gvfs, sshfs, rclone) can't be ended until the share answers, so a
"timeout of 20 seconds" became a wait for good. Here a program killed is
given END_SECONDS to go; one that hasn't is left to go when it can, its
output let go of, and the caller carries on.

And none is left behind when the app quits: one still running then is killed
(track, _end_all). Left to it, a program waiting on a hard-mounted share that
has gone (NFS) waited on, an orphan, until the share answered.
"""

from __future__ import annotations

import atexit
import subprocess
import threading
import time

# How long a program killed is waited for before it is left to it.
END_SECONDS = 2.0
# How often a program that can be called off (run's `cancel`) is checked on.
CANCEL_POLL_SECONDS = 0.1

_live_lock = threading.Lock()
# The programs running that are killed if the app quits first.
_live: set[subprocess.Popen] = set()


def track(proc: subprocess.Popen) -> subprocess.Popen:
    """`proc`, to be killed if the app quits while it runs; `untrack` it once
    done with it."""
    with _live_lock:
        _live.add(proc)
    return proc


def untrack(proc: subprocess.Popen) -> None:
    with _live_lock:
        _live.discard(proc)


@atexit.register
def _end_all() -> None:
    """The app is quitting: every program it started that is still running
    is killed, not waited for."""
    with _live_lock:
        live = list(_live)
    for proc in live:
        try:
            proc.kill()
        except OSError:
            pass


def end(proc: subprocess.Popen, close: bool = True) -> None:
    """Kill `proc`, and wait for it to go - END_SECONDS at most. Its pipes are
    closed, unless `close` is False: a pipe another thread is still reading
    can't be closed until that read ends, which is what isn't waited for."""
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(END_SECONDS)
    except subprocess.TimeoutExpired:
        pass        # Popen reaps it when it does go
    for stream in (proc.stdin, proc.stdout, proc.stderr) if close else ():
        if stream is not None:
            try:
                stream.close()
            except OSError:
                pass


def run(args, *, timeout: float, input=None, capture_output: bool = False, stdin=None,
        stdout=None, stderr=None, text: bool = False, env=None,
        check: bool = False, cancel=None) -> subprocess.CompletedProcess:
    """As subprocess.run, for the arguments the app uses; a program that
    takes longer than `timeout` is ended (see `end`) and TimeoutExpired raised.
    So is one still running when `cancel` (a threading.Event) is set: a Stop
    doesn't wait out the timeout of a program waiting on a share that has gone."""
    if capture_output:
        stdout = stderr = subprocess.PIPE
    if input is not None:
        stdin = subprocess.PIPE
    proc = track(subprocess.Popen(args, stdin=stdin, stdout=stdout, stderr=stderr, text=text,
                                  env=env))
    deadline = time.monotonic() + timeout
    try:
        while True:
            left = max(0.0, deadline - time.monotonic())
            try:
                # Asked again after a timeout, communicate loses nothing.
                out, err = proc.communicate(
                    input, timeout=left if cancel is None else min(left, CANCEL_POLL_SECONDS))
                break
            except subprocess.TimeoutExpired:
                called_off = cancel is not None and cancel.is_set()
                if time.monotonic() < deadline and not called_off:
                    continue
                end(proc)
                raise subprocess.TimeoutExpired(args, timeout) from None
    except subprocess.TimeoutExpired:
        raise
    except BaseException:
        end(proc)
        raise
    finally:
        untrack(proc)
    done = subprocess.CompletedProcess(args, proc.returncode, out, err)
    if check:
        done.check_returncode()
    return done


def kill_when(proc: subprocess.Popen, cancel) -> threading.Event:
    """Kill `proc` as soon as `cancel` is set - not when the caller next reads
    its output: a program reading from a share that has stalled prints
    nothing. Set the event returned once done with it."""
    finished = threading.Event()

    def watch():
        while not finished.wait(0.1):
            if cancel is not None and cancel.is_set():
                try:
                    proc.kill()
                except OSError:
                    pass
                return

    if cancel is not None:
        threading.Thread(target=watch, daemon=True, name="mediabrowser-cancel").start()
    return finished
