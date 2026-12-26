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
    # os.path's, which say no of what this isn't let see: pathlib's raise, and one such
    # folder would end the scan of the whole library.
    bdmv = path / BDMV
    return (
        os.path.isfile(bdmv / "index.bdmv")
        and os.path.isdir(bdmv / "PLAYLIST")
        and os.path.isdir(bdmv / "STREAM")
    )


def _being_copied(what: str) -> str:
    return f"its {what}: if it's still being copied, rescan when that's done"


def _couldnt_be_read(what: str, error: OSError) -> str:
    return f"{what} couldn't be read: {error.strerror or error}"


def _not_a_bluray(bdmv: Path) -> tuple[str, bool]:
    """Why a folder called BDMV, in some case or other, isn't read as a Blu-ray's; and
    whether it could be looked in at all."""
    if bdmv.name != BDMV:
        # libbluray and mpv ask for the disc's files by name, in capitals.
        return (f"its {bdmv.name} folder isn't in capitals, and neither libbluray nor mpv "
                f"finds it like that: rename it to {BDMV}"), True
    try:
        names = os.listdir(bdmv)
    except OSError as error:
        return _couldnt_be_read(f"its {BDMV} folder", error), False
    missing = [part for part in ("index.bdmv", "PLAYLIST", "STREAM") if part not in names]
    if not missing:
        return f"what's in its {BDMV} folder couldn't be read", True
    return _being_copied(f"{BDMV} folder has no {' or '.join(missing)}"), True


def _not_a_dvd(folder: Path) -> tuple[str, bool]:
    """The same of a VIDEO_TS folder. Nothing is said of one with none of a DVD in it:
    some Blu-ray rips come with an empty one."""
    try:
        names = [name.upper() for name in os.listdir(folder)]
    except OSError as error:
        return _couldnt_be_read(f"its {folder.name} folder", error), False
    if dvd.VMG_IFO in names:
        return f"what's in its {folder.name} folder couldn't be read", True
    if not any(name.endswith((".VOB", ".IFO", ".BUP")) for name in names):
        return "", True
    return _being_copied(f"{folder.name} folder has no {dvd.VMG_IFO}"), True


class ScanCancelled(Exception):
    pass


def find_media_units(root: Path, cancel=None, on_folder=None, on_skipped=None,
                     on_unlisted=None, on_incomplete=None):
    """Walk root recursively. Yields ("bluray", disc_root_path), ("dvd",
    disc_root_path) or ("file", file_path): a folder with both a Blu-ray's
    and a DVD's structure in it is one of each.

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
    found and wasn't, and `on_unlisted(folder, why)` each folder that wasn't
    looked in - one that couldn't be listed, a link - so that what is in it
    isn't taken as gone. `on_incomplete(kind, disc_root_path, why)` is told
    each disc some of whose files aren't there, and says whether it is one
    known already: its pieces aren't then taken for videos of their own.
    """
    root = Path(root)

    def skipped(path, why):
        if on_skipped is not None:
            on_skipped(path, why)

    def unlisted(error: OSError):
        if on_unlisted is not None and error.filename is not None:
            on_unlisted(Path(error.filename), _couldnt_be_read("this folder", error))

    def incomplete(kind, path, why) -> bool:
        if on_incomplete is not None:
            return bool(on_incomplete(kind, path, why))
        skipped(path, why)
        return False

    for dirpath, dirnames, filenames in os.walk(root, onerror=unlisted):
        if cancel is not None and cancel.is_set():
            raise ScanCancelled()
        dirpath = Path(dirpath)
        if on_folder is not None:
            on_folder(dirpath)
        # A stable order makes a scan's progress (and its results) the same
        # from one run to the next.
        dirnames.sort()

        # Whether there's a disc here, read now or known already: what's in its own
        # folders is then its pieces.
        disc = False
        # The VIDEO_TS folder itself, where that is what was copied.
        bare_dvd = dirpath.name.upper() == dvd.FOLDER
        for kind, name, is_root, why_not in (
                ("bluray", BDMV, is_bluray_root, _not_a_bluray),
                ("dvd", dvd.FOLDER, dvd.is_dvd_root, _not_a_dvd)):
            if is_root(dirpath):
                disc = True
                yield (kind, dirpath)
                continue
            folders = [dirpath / each for each in dirnames if each.upper() == name]
            if kind == "dvd" and bare_dvd and dirpath == root:
                folders = [dirpath]
            for folder in folders:
                why, readable = why_not(folder)
                if why:
                    disc |= incomplete(kind, dirpath, why)
                if not readable and folder != dirpath:
                    dirnames.remove(folder.name)  # said already
        if disc:
            if bare_dvd:
                # Every file in it is the disc's.
                dirnames[:] = []
                continue
            dirnames[:] = [name for name in dirnames if name.upper() not in DISC_FOLDERS]
        for name in dirnames:
            # os.walk doesn't go into one.
            if os.path.islink(dirpath / name) and on_unlisted is not None:
                on_unlisted(dirpath / name, LINK)

        for fname in filenames:
            ext = Path(fname).suffix.lower()
            if ext in config.MEDIA_EXTENSIONS:
                yield ("file", dirpath / fname)
            elif ext in IMAGE_EXTENSIONS:
                skipped(dirpath / fname, IMAGE)
