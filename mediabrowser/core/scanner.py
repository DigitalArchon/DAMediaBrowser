# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later

import os
from pathlib import Path

from . import config, dvd

BDMV = "BDMV"
# What a disc's own folder holds of the disc: its pieces, not videos of their own. Upper
# case, as they're compared. Anything else beside them - other videos, other discs - is
# the library's, and is looked at like any other folder.
DISC_FOLDERS = frozenset((
    BDMV, "CERTIFICATE", "AACS", "MAKEMKV", "ANY!", dvd.FOLDER, "AUDIO_TS", "JACKET_P",
))
# Disc images: nothing here can look inside one.
IMAGE_EXTENSIONS = frozenset((".iso",))

IMAGE = "a disc image, which can't be read: extract it to a folder of its own"
LINK = "a link to another folder: links aren't followed"


def is_bluray_root(path: Path) -> bool:
    bdmv = path / BDMV
    return (
        (bdmv / "index.bdmv").is_file()
        and (bdmv / "PLAYLIST").is_dir()
        and (bdmv / "STREAM").is_dir()
    )


def _not_a_disc(folder: Path, name: str) -> str:
    """Why `folder`, which has a folder called `name` - BDMV, in some case or other -
    isn't read as a Blu-ray."""
    if name != BDMV:
        # libbluray and mpv ask for the disc's files by name, in capitals.
        return (f"its {name} folder isn't in capitals, and neither libbluray nor mpv finds "
                f"it like that: rename it to {BDMV}")
    bdmv = folder / BDMV
    missing = [part for part, there in (
        ("index.bdmv", (bdmv / "index.bdmv").is_file()),
        ("PLAYLIST", (bdmv / "PLAYLIST").is_dir()),
        ("STREAM", (bdmv / "STREAM").is_dir()),
    ) if not there]
    return (f"its {BDMV} folder has no {' or '.join(missing)}: if it's still being copied, "
            "rescan when that's done")


class ScanCancelled(Exception):
    pass


def find_media_units(root: Path, cancel=None, on_folder=None, on_skipped=None,
                     on_unlisted=None):
    """Walk root recursively. Yields ("bluray", disc_root_path), ("dvd",
    disc_root_path) or ("file", file_path).

    A disc's own folders (DISC_FOLDERS) are not descended into once it is
    detected: a DVD's VOBs are its titles' pieces, not videos of their own.
    What else is in the same folder is: a disc copied straight into a folder
    of videos doesn't take the place of all of them.

    `cancel` (a threading.Event) is checked in every folder, not just between
    videos: a tree the size of a whole drive can hold thousands of folders
    with nothing in them, and that walk is exactly what someone who picked
    the wrong folder wants to stop. `on_folder` is told each folder as it is
    entered, so progress shows something moving in the meantime.

    `on_skipped(path, why)` is told what looks as if it should have been
    found and wasn't, and `on_unlisted(folder, why)` each folder that
    couldn't be listed - so that what is in one isn't taken as gone.
    """
    root = Path(root)

    def skipped(path, why):
        if on_skipped is not None:
            on_skipped(path, why)

    def unlisted(error: OSError):
        if on_unlisted is not None and error.filename is not None:
            on_unlisted(Path(error.filename), error.strerror or str(error))

    for dirpath, dirnames, filenames in os.walk(root, onerror=unlisted):
        if cancel is not None and cancel.is_set():
            raise ScanCancelled()
        dirpath = Path(dirpath)
        if on_folder is not None:
            on_folder(dirpath)
        # A stable order makes a scan's progress (and its results) the same
        # from one run to the next.
        dirnames.sort()

        disc = None
        if is_bluray_root(dirpath):
            disc = "bluray"
        elif dvd.is_dvd_root(dirpath):
            disc = "dvd"
        if disc is not None:
            yield (disc, dirpath)
            if disc == "dvd" and dirpath.name.upper() == dvd.FOLDER:
                # The VIDEO_TS folder itself: every file in it is the disc's.
                dirnames[:] = []
                continue
            dirnames[:] = [name for name in dirnames if name.upper() not in DISC_FOLDERS]
        else:
            for name in dirnames:
                if name.upper() == BDMV:
                    skipped(dirpath, _not_a_disc(dirpath, name))
        for name in dirnames:
            # os.walk doesn't go into one.
            if (dirpath / name).is_symlink():
                skipped(dirpath / name, LINK)

        for fname in filenames:
            ext = Path(fname).suffix.lower()
            if ext in config.MEDIA_EXTENSIONS:
                yield ("file", dirpath / fname)
            elif ext in IMAGE_EXTENSIONS:
                skipped(dirpath / fname, IMAGE)
