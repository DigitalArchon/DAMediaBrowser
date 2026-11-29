# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Measuring a video's audio from a dialog without freezing it.

Decoding a concert's soundtrack takes anywhere from a few seconds to a
minute, so it runs on a worker thread and reports a percentage. The result
is cached for the session, so a second dialog on the same video gets it at
once. Nothing here looks at the file on the GUI thread: on a share that
has gone, that look would freeze the dialog. What was measured is found by
the fingerprint the file had then; a new measurement looks again, on its
worker.
"""

from __future__ import annotations

import threading

from mediabrowser.core import audio_levels, chaptergen, disk, library, stage_light
from mediabrowser.gui.worker import run_job


def can_analyse(video) -> bool:
    """Only files: ffmpeg reads them directly, where a Blu-ray or DVD folder
    would need reading through the disc - and discs have chapters anyway.
    """
    return video.get("type") == "file"


def cached(video):
    path = video["path"]
    return audio_levels.peek_cached(path, audio_levels.latest_fingerprint(path))


def cached_light(video, levels):
    """Stage lighting already sampled this session for these levels' gaps."""
    times = chaptergen.light_sample_times(levels, video["duration"])
    path = video["path"]
    return stage_light.peek_cached(path, stage_light.latest_fingerprint(path), times)


def start_light(parent, video, levels, cancel: threading.Event, *,
                on_progress, on_done, on_failed):
    """Sample the stage lighting around each quiet stretch the audio found,
    on a worker thread. The result is {seconds: brightness}."""
    path = video["path"]
    times = chaptergen.light_sample_times(levels, video["duration"])

    def work(progress_cb):
        def sample(watch, stop):
            watch.beat(path)

            def moved_on(percent):
                watch.beat()
                progress_cb(str(percent))

            return stage_light.cached_sample(path, library.file_fingerprint(path), times,
                                             progress_cb=moved_on, cancel=stop)

        # On a share that stops answering, it ends (disk.watched) - as if there
        # were no light to go by - rather than wait for good.
        return disk.watched(path, sample, cancel)

    return run_job(
        parent,
        work,
        wants_progress=True,
        on_progress=lambda text: on_progress(int(text)),
        on_done=on_done,
        on_failed=on_failed,
    )


def start(parent, video, cancel: threading.Event, *, on_progress, on_done, on_failed):
    """Measure `video`'s audio on a worker thread. Returns the job, which
    the caller must keep referenced until it finishes.
    """
    path = video["path"]
    duration = video.get("duration")

    def work(progress_cb):
        return audio_levels.measured(
            path, duration=duration,
            progress_cb=lambda percent: progress_cb(str(percent)),
            cancel=cancel,
        )

    return run_job(
        parent,
        work,
        wants_progress=True,
        on_progress=lambda text: on_progress(int(text)),
        on_done=on_done,
        on_failed=on_failed,
    )
