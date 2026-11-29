# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Cover art for the grid, found once and cached.

These places are tried, cheapest and most trustworthy first:

  1. a cover file sitting beside the video - whoever put it there meant it;
  2. for a file, artwork embedded in it, as a music-video rip usually has;
     for a Blu-ray, the disc's own artwork - the thumbnail its maker put in
     BDMV/META/DL for players to show in their disc menus;
  3. the Cover Art Archive, when the chapters were named from a MusicBrainz
     release and so the release id is known - and only when Settings →
     Privacy allows it;
  4. a frame from the middle of the video (a file's, or a disc title's,
     through libbluray) - never as good as real artwork, but far better
     than a blank square, and it is at least of this video.

Every step shells out or waits on the network, so nothing here may be called
from the GUI thread. Results are cached under the data directory, keyed by
video id, and a video that yields nothing is remembered as such so the
expensive steps are not retried on every launch.
"""

import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

from . import atomic, config, disk, hostenv, netguard, outbound, privacy, procs

FFMPEG_TIMEOUT_SECONDS = 20
FETCH_TIMEOUT_SECONDS = 15
# A sleeve is a few hundred KB; anything far bigger isn't one.
MAX_COVER_BYTES = 20 * 1024 * 1024

# Written instead of an image when every source has been tried and failed,
# so the next launch shows the placeholder immediately rather than running
# ffmpeg over the whole library again.
MISS_SUFFIX = ".none"


# What an id may look like to name a file in the cache. The app's own are
# hexadecimal; a library file or catalog edited by hand could say anything,
# and nothing it says may reach outside the cache (config.own refuses that
# too, but one bad id mustn't stop every cover after it).
_SAFE_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _safe(video_id) -> bool:
    return isinstance(video_id, str) and _SAFE_ID.fullmatch(video_id) is not None


def cached_path(video_id: str) -> Path:
    return config.ARTWORK_DIR / f"{video_id}.jpg"


def _miss_path(video_id: str) -> Path:
    return config.ARTWORK_DIR / f"{video_id}{MISS_SUFFIX}"


def lookup(video_id: str) -> Path | None:
    """The cached cover for this video, without going and finding one.

    Cheap enough to call while building the grid: it's called for every
    video on the shelf each time it's filled, so it asks the disk with a
    plain string rather than building a Path first.
    """
    if not _safe(video_id):
        return None
    path = os.path.join(config.ARTWORK_DIR, f"{video_id}.jpg")
    return Path(path) if os.path.exists(path) else None


def is_resolved(video_id: str) -> bool:
    """Whether this video has been looked at before, found or not. An id
    that can't name a cache file counts as looked at: there's nothing to do."""
    if not _safe(video_id):
        return True
    folder = str(config.ARTWORK_DIR)
    return (os.path.exists(os.path.join(folder, f"{video_id}.jpg"))
            or os.path.exists(os.path.join(folder, f"{video_id}{MISS_SUFFIX}")))


def forget(video_id: str) -> None:
    if not _safe(video_id):
        return
    config.own(cached_path(video_id)).unlink(missing_ok=True)
    config.own(_miss_path(video_id)).unlink(missing_ok=True)


def forget_all() -> None:
    """Every cached cover, found or not."""
    if not config.ARTWORK_DIR.is_dir():
        return
    # The *.jpg take in what a find cut short by a crash left (atomic.temp_beside).
    for path in [*config.ARTWORK_DIR.glob("*.jpg"), *config.ARTWORK_DIR.glob(f"*{MISS_SUFFIX}")]:
        config.own(path).unlink(missing_ok=True)


def find(video_id: str, video: dict, release_id: str | None = None) -> Path | None:
    """Find and cache a cover for this video. Slow; worker thread only."""
    if not _safe(video_id):
        return None
    config.ensure_artwork_dir()
    existing = lookup(video_id)
    if existing is not None:
        return existing

    # Every file written below is this one, or the miss marker beside it - by
    # way of a file of its own beside it (`work`), put in its place whole once a
    # source has made it: ffmpeg writes as it goes, and a cover cut short by a
    # crash was there to be shown, half drawn, at every launch after.
    target = config.own(cached_path(video_id))
    config.own(_miss_path(video_id))
    work = config.own(atomic.temp_beside(target))
    source = Path(video["path"])
    is_disc = video.get("type") in ("bluray", "dvd")
    folder = source if is_disc else source.parent

    try:
        for attempt in (
            lambda: _from_sibling_file(folder, work),
            lambda: (_from_disc_artwork(source, work) if video.get("type") == "bluray"
                     else False if is_disc else _from_embedded_art(source, work)),
            lambda: _from_cover_art_archive(release_id, work),
            # A frame grab is last: it always produces something, so anything
            # better than it must be tried first.
            lambda: _from_disc_frame(video, work) if is_disc
            else _from_frame(source, video.get("duration"), work),
        ):
            try:
                if attempt() and work.exists() and work.stat().st_size > 0:
                    atomic.replace(work, target)
                    _miss_path(video_id).unlink(missing_ok=True)
                    return target
            except Exception:
                # One source failing is ordinary - a file with no embedded art,
                # a release with no scan - and must not stop the others.
                continue
    finally:
        work.unlink(missing_ok=True)

    target.unlink(missing_ok=True)
    # No cover, for good - but only when the video could be looked at: one on
    # a share that has dropped would otherwise be marked as having none, and
    # not looked at again when the share is back.
    if disk.there(source):
        _miss_path(video_id).touch()
    return None


# --- sources -------------------------------------------------------------


def _from_sibling_file(folder: Path, target: Path) -> bool:
    for name in config.COVER_FILENAMES:
        candidate = folder / name
        if candidate.is_file():
            return _rescale(candidate, target)
    return False


# Where a Blu-ray keeps the thumbnails its maker made for players' disc menus
# (the "disc library" metadata), as JPEG or PNG at one or two sizes.
DISC_ARTWORK_FOLDER = ("BDMV", "META", "DL")
DISC_ARTWORK_SUFFIXES = (".jpg", ".jpeg", ".png")


def _from_disc_artwork(disc: Path, target: Path) -> bool:
    """The disc's own artwork: the largest of its menu thumbnails."""
    folder = disc.joinpath(*DISC_ARTWORK_FOLDER)
    try:
        candidates = [path for path in folder.iterdir()
                      if path.suffix.lower() in DISC_ARTWORK_SUFFIXES and path.is_file()]
    except OSError:
        return False
    for candidate in sorted(candidates, key=lambda path: path.stat().st_size, reverse=True):
        if _rescale(candidate, target):
            return True
    return False


def _from_disc_frame(video: dict, target: Path) -> bool:
    """A frame from the middle of a disc title, read through libbluray or
    from a DVD's VOBs - the same way the AI is shown a disc's frames."""
    from . import frames

    midpoint = max(1.0, (video.get("duration") or 60.0) / 2)
    data = frames.grab(video, midpoint)
    return bool(data) and _rescale_bytes(data, target)


def _from_embedded_art(source: Path, target: Path) -> bool:
    """Cover art carried inside the container, as an attached picture."""
    return _run_ffmpeg([
        "-i", str(source),
        "-map", "0:v:disp:attached_pic",
        "-frames:v", "1",
        "-vf", _SCALE,
        str(target),
    ])


def _from_frame(source: Path, duration, target: Path) -> bool:
    """A frame from the middle, which beats a blank square."""
    midpoint = max(1.0, (duration or 60.0) / 2)
    return _run_ffmpeg([
        # Before -i so ffmpeg seeks rather than decoding up to the point.
        "-ss", f"{midpoint:.3f}",
        "-i", str(source),
        "-frames:v", "1",
        "-vf", _SCALE,
        str(target),
    ])


def _from_cover_art_archive(release_id, target: Path) -> bool:
    if not release_id or not privacy.allowed(privacy.COVER_ART):
        return False
    url = config.COVER_ART_ARCHIVE_URL.format(mbid=release_id)
    request = urllib.request.Request(
        url, headers={"User-Agent": config.MUSICBRAINZ_USER_AGENT}
    )
    what = f"the cover of MusicBrainz release {release_id}"
    # The archive sends the request on to the Internet Archive, which keeps
    # the pictures: every step of the way is held to netguard's rules.
    how = ("Over https to coverartarchive.org and the Internet Archive, which can "
           "read which release was asked for")
    entry = outbound.begin("Cover Art Archive", url, what, outbound.CLEAR, how)
    try:
        with netguard.urlopen(request, FETCH_TIMEOUT_SECONDS) as response:
            data = response.read(MAX_COVER_BYTES + 1)
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        refused = isinstance(exc, netguard.REFUSALS)
        outbound.finish(entry, outbound.REFUSED if refused else outbound.FAILED,
                        netguard.reason(exc))
        return False
    except Exception as exc:  # http.client's own, say: listed, and on as before
        outbound.finish(entry, outbound.FAILED, f"{type(exc).__name__}: {exc}")
        raise
    outbound.finish(entry)
    if len(data) > MAX_COVER_BYTES:
        return False
    # Whatever the archive served, normalise it to the cache's own shape.
    return bool(data) and _rescale_bytes(data, target)


# --- ffmpeg --------------------------------------------------------------

_SCALE = (
    f"scale={config.ARTWORK_SIZE}:{config.ARTWORK_SIZE}"
    ":force_original_aspect_ratio=decrease"
)


def _rescale(source: Path, target: Path) -> bool:
    return _run_ffmpeg(["-i", str(source), "-frames:v", "1", "-vf", _SCALE, str(target)])


def _rescale_bytes(data: bytes, target: Path) -> bool:
    """An image downloaded or grabbed, scaled into the cache. It goes by way
    of a file of its own beside the target: ffmpeg won't read and write
    the same file ("Output same as Input"), so scaling it in place failed."""
    part = config.own(atomic.temp_beside(target))
    try:
        part.write_bytes(data)
        return _rescale(part, target)
    finally:
        part.unlink(missing_ok=True)


def _run_ffmpeg(args) -> bool:
    try:
        result = procs.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-nostdin", *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=FFMPEG_TIMEOUT_SECONDS,
            check=False,
            env=hostenv.host_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0
