# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Single frames of a video, as small JPEGs, for showing to a model.

A concert Blu-ray usually puts the song's title on screen a few seconds
after it starts, and the stage, the projection and the band's positions
say plenty about which song it is even when it doesn't. A frame 512 pixels
wide keeps a caption legible and costs a model a couple of hundred tokens,
so a whole concert's chapter starts go in one request.

Files are read directly; a Blu-ray folder goes through ffmpeg's bluray:
protocol with the title's playlist, and a DVD title is read from its VOBs
(core.dvd) into ffmpeg's input. Like stage_light, each grab is one ffmpeg
seek, and several run at once because each is mostly waiting.
"""

from __future__ import annotations

import subprocess
import threading
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor

from . import hostenv, procs
from .audio_levels import Cancelled

FRAME_WIDTH = 512
# JPEG quality for ffmpeg's mjpeg encoder: 2 is best, 31 worst. 5 keeps
# small caption text readable without the file growing past ~40KB.
JPEG_QUALITY = 5
WORKERS = 4
TIMEOUT_SECONDS = 40


def ffmpeg_input(video: dict, seconds: float, position=None) -> list[str]:
    """The ffmpeg arguments that open a library video at `seconds`.

    A file is seeked by time. A Blu-ray title goes through ffmpeg's bluray:
    protocol, which can't be seeked by time (its timestamps start hours in
    and its duration reads as seconds), so it is seeked by byte to
    `position` - (offset, seconds_before) from bluray.byte_positions - and
    decoded the last stretch.
    """
    if video.get("type") == "bluray":
        args = []
        if position is not None:
            args += ["-skip_initial_bytes", str(position[0])]
        if video.get("playlist") is not None:
            args += ["-playlist", str(video["playlist"])]
        args += ["-i", f"bluray:{video['path']}"]
        if position is not None and position[1] > 0.05:
            args += ["-ss", f"{position[1]:.2f}"]
        return args
    return ["-ss", f"{max(0.0, seconds):.2f}", "-i", str(video["path"])]


def positions_for(video: dict, times) -> dict:
    """Disc positions for `times` - a Blu-ray's bytes, a DVD's sectors - or
    {} for a file (which needs none) or a disc that couldn't be opened."""
    if video.get("type") == "dvd":
        from . import dvd

        found = {}
        for t in times:
            try:
                found[t] = dvd.position(video, t)
            except Exception:
                continue
        return found
    if video.get("type") != "bluray":
        return {}
    from . import bluray

    try:
        return bluray.byte_positions(video["path"], video.get("title_idx", 0), times)
    except Exception:
        return {}


def grab(video: dict, seconds: float, width: int = FRAME_WIDTH, position=None) -> bytes | None:
    """The frame at `seconds`, as JPEG bytes, or None if there is no
    picture there. `position` is the Blu-ray byte position (see
    ffmpeg_input); looked up here if not given."""
    if video.get("type") in ("bluray", "dvd") and position is None:
        position = positions_for(video, [seconds]).get(seconds)
        if position is None:
            return None
    feed = None
    if video.get("type") == "dvd":
        from . import dvd

        source, feed = dvd.ffmpeg_source(video, seconds, position)
    else:
        source = ffmpeg_input(video, seconds, position)
    returncode, stdout = run_ffmpeg(
        [
            "ffmpeg", "-v", "error", "-nostdin",
            *source,
            "-frames:v", "1", "-an", "-sn",
            "-vf", f"scale={width}:-2",
            "-q:v", str(JPEG_QUALITY),
            "-f", "image2pipe", "-c:v", "mjpeg", "-",
        ],
        feed,
    )
    if returncode != 0 or not stdout.startswith(b"\xff\xd8"):
        return None
    return stdout


def _shape(jpeg: bytes) -> tuple[int, int, bytes] | None:
    """A JPEG's width, its height, and all its frame header says of it - those and how
    its colour is kept; None if it has none."""
    at = 2
    while at + 4 <= len(jpeg) and jpeg[at] == 0xFF:
        marker, length = jpeg[at + 1], int.from_bytes(jpeg[at + 2:at + 4], "big")
        if marker == 0xDA:
            break
        # SOF0-SOF15, less the tables and the arithmetic coder's in among them.
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            header = jpeg[at + 4:at + 2 + length]
            if len(header) < 6:
                break
            return (int.from_bytes(header[3:5], "big"), int.from_bytes(header[1:3], "big"),
                    header)
        at += 2 + length
    return None


def _alike(pictures: list[bytes]) -> list[bytes] | None:
    """Pictures that are all one size and kind, each whole in the middle of a black
    ground where it wasn't; None if one can't be read."""
    shapes = [_shape(picture) for picture in pictures]
    if None in shapes:
        return None
    if len({header for _width, _height, header in shapes}) == 1:
        return pictures
    # Even, as the encoder's halved colour wants them.
    width = max(shape[0] for shape in shapes) + 1 & ~1
    height = max(shape[1] for shape in shapes) + 1 & ~1

    def fitted(picture: bytes) -> bytes | None:
        returncode, stdout = run_ffmpeg(
            [
                "ffmpeg", "-v", "error",
                "-f", "image2pipe", "-c:v", "mjpeg", "-i", "-", "-frames:v", "1",
                "-vf", f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,format=yuvj420p",
                "-q:v", "2", "-f", "image2pipe", "-c:v", "mjpeg", "-",
            ],
            lambda pipe, stop: pipe.write(picture),
        )
        return stdout if returncode == 0 and stdout.startswith(b"\xff\xd8") else None

    with ThreadPoolExecutor(WORKERS) as pool:
        made = list(pool.map(fitted, pictures))
    return None if None in made else made


def sheet(pictures: list[bytes], columns: int) -> bytes | None:
    """Several frames of one video as one JPEG: a grid, `columns` wide, read left to
    right and then down, each frame at its own size. None if it couldn't be made with
    every one of them on it."""
    # A frame unlike the one before - a video whose picture changes size part way - has
    # ffmpeg begin the grid again, and lose the ones already on it.
    pictures = _alike(pictures)
    if pictures is None:
        return None
    rows = -(-len(pictures) // columns)
    returncode, stdout = run_ffmpeg(
        [
            "ffmpeg", "-v", "error",
            "-f", "image2pipe", "-framerate", "1", "-c:v", "mjpeg", "-i", "-",
            "-vf", f"tile={columns}x{rows}", "-frames:v", "1",
            "-q:v", str(JPEG_QUALITY), "-f", "image2pipe", "-c:v", "mjpeg", "-",
        ],
        lambda pipe, stop: pipe.write(b"".join(pictures)),
    )
    if returncode != 0 or not stdout.startswith(b"\xff\xd8"):
        return None
    return stdout


def run_ffmpeg(args, feed=None, timeout: float = TIMEOUT_SECONDS) -> tuple[int | None, bytes]:
    """Run ffmpeg for what it writes to its output, and (returncode,
    output); None for a returncode when it couldn't run or took too long.
    `feed`, given, writes its input - a DVD's sectors - on a thread of its
    own, and stops when ffmpeg has had all it wants."""
    try:
        proc = subprocess.Popen(
            args, stdin=subprocess.PIPE if feed else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=hostenv.host_env(),
        )
    except OSError:
        return None, b""
    procs.track(proc)
    stop = threading.Event()
    killed = threading.Event()
    timer = threading.Timer(timeout, lambda: (killed.set(), stop.set(), proc.kill()))
    timer.daemon = True
    timer.start()

    def write():
        try:
            feed(proc.stdin, stop)
        except (OSError, ValueError):
            pass  # ffmpeg has stopped reading: it has its frame
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    writer = threading.Thread(target=write, daemon=True) if feed else None
    if writer is not None:
        writer.start()
    # Read on a thread of its own: killed at the timeout, ffmpeg closes its
    # output at once - unless it is waiting on a share that has gone, which
    # even a kill can't end until the share answers. Then it's left to it.
    read: list[bytes] = []
    reader = threading.Thread(target=lambda: read.append(proc.stdout.read()), daemon=True)
    reader.start()
    try:
        reader.join(timeout + procs.END_SECONDS)
        if reader.is_alive():
            killed.set()
            procs.end(proc, close=False)
        else:
            try:
                proc.wait(procs.END_SECONDS)
            except subprocess.TimeoutExpired:
                killed.set()
                procs.end(proc, close=False)
    finally:
        procs.untrack(proc)
        stop.set()
        timer.cancel()
        if writer is not None:
            writer.join(timeout=5)
    if killed.is_set() or not read:
        return None, b""
    return proc.returncode, read[0]


def grab_many(video: dict, times, progress_cb=None, cancel: threading.Event | None = None,
              width: int = FRAME_WIDTH) -> dict[float, bytes]:
    """{time: jpeg} for each of `times` that has a picture. progress_cb gets
    a whole percentage; `cancel` stops it with audio_levels.Cancelled."""
    times = list(times)
    result: dict[float, bytes] = {}
    if not times:
        return result
    # One trip through libbluray for every position, not one per frame.
    positions = positions_for(video, times)
    if video.get("type") in ("bluray", "dvd"):
        times = [t for t in times if t in positions]
        if not times:
            return result
    done = 0
    last_percent = -1
    with ThreadPoolExecutor(WORKERS) as pool:
        futures = {
            pool.submit(grab, video, t, width, positions.get(t)): t for t in times
        }
        for future in futures:
            if cancel is not None and cancel.is_set():
                for pending in futures:
                    pending.cancel()
                raise Cancelled("frame grab cancelled")
            frame = future.result()
            if frame is not None:
                result[futures[future]] = frame
            done += 1
            percent = int(100 * done / len(times))
            if progress_cb and percent != last_percent:
                last_percent = percent
                progress_cb(percent)
    return result


# Frames already grabbed this session, so asking the model again about the
# same video (with a different tracklist, say) doesn't decode them again.
# Oldest first, and no bigger than MAX_CACHE_BYTES: an Identify run over a
# big library grabs tens of thousands of frames, which mustn't all stay.
_cache: OrderedDict[tuple, bytes | None] = OrderedDict()
_cache_bytes = 0
_cache_lock = threading.Lock()
MAX_CACHE_BYTES = 256 * 1024 * 1024


def clear_cache() -> None:
    """Forget everything measured: all library data is being deleted."""
    global _cache_bytes
    with _cache_lock:
        _cache.clear()
        _cache_bytes = 0


def _remember(key: tuple, data: bytes | None) -> None:
    """Under the lock: keep a frame, letting the oldest go once the cache
    is past its ceiling."""
    global _cache_bytes
    _cache_bytes -= len(_cache.pop(key, None) or b"")
    _cache[key] = data
    _cache_bytes += len(data or b"")
    while _cache_bytes > MAX_CACHE_BYTES and len(_cache) > 1:
        _key_gone, gone = _cache.popitem(last=False)
        _cache_bytes -= len(gone or b"")


def _key(video: dict, seconds: float, width: int):
    kind = video.get("type")
    title = video.get("playlist") if kind == "bluray" else video.get("title_idx")
    # The kind too: a Blu-ray and a DVD can be in one folder.
    return (video["path"], kind, title, round(seconds, 2), width)


def cached_grab_many(video: dict, times, progress_cb=None, cancel=None,
                     width: int = FRAME_WIDTH) -> dict[float, bytes]:
    """grab_many, remembering every frame for the session."""
    times = list(times)
    with _cache_lock:
        wanted = [t for t in times if _key(video, t, width) not in _cache]
    fresh = (
        grab_many(video, wanted, progress_cb=progress_cb, cancel=cancel, width=width)
        if wanted else {}
    )
    with _cache_lock:
        for t in wanted:
            _remember(_key(video, t, width), fresh.get(t))
        return {
            t: _cache[_key(video, t, width)]
            for t in times if _cache.get(_key(video, t, width)) is not None
        }
