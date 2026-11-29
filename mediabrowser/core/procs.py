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
"""

from __future__ import annotations

import subprocess

# How long a program killed is waited for before it is left to it.
END_SECONDS = 2.0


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
        check: bool = False) -> subprocess.CompletedProcess:
    """As subprocess.run, for the arguments the app uses; a program that
    takes longer than `timeout` is ended (see `end`) and TimeoutExpired raised."""
    if capture_output:
        stdout = stderr = subprocess.PIPE
    if input is not None:
        stdin = subprocess.PIPE
    proc = subprocess.Popen(args, stdin=stdin, stdout=stdout, stderr=stderr, text=text, env=env)
    try:
        out, err = proc.communicate(input, timeout=timeout)
    except subprocess.TimeoutExpired:
        end(proc)
        raise
    except BaseException:
        end(proc)
        raise
    done = subprocess.CompletedProcess(args, proc.returncode, out, err)
    if check:
        done.check_returncode()
    return done
