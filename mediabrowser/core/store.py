# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later

import copy
import hashlib
import json
import os
import re
import threading
import time
from pathlib import Path

from . import atomic, config, naming, netguard, protection, safejson

# The AI endpoint's address (core.ai.SETTING_BASE_URL), kept free of a password.
AI_ENDPOINT = "ai_base_url"

DEFAULT_APP_SETTINGS = {
    "musicbrainz_format": "xml",
    # The Nano-GPT model and endpoint: see core.ai. The key is in the keyring.
    "ai_model": "anthropic/claude-sonnet-5",
    "ai_base_url": "https://nano-gpt.com/api/v1",
    "ai_frames_per_chapter": 2,
    "ai_search": "kagi",
}


# --- the app's own files that can't be read --------------------------------------
#
# A library's record, or settings.json, that can't be read is never taken for
# one that isn't there: the next save would write over it, and the names and
# chapters in it - or every setting - would be gone for good. What happens
# depends on why it can't be read:
#
# - Damaged (not JSON, or not the shape the app writes): it can't be mended by
#   waiting, so it is set aside beside where it was, under a name nothing else
#   uses - libraries/<name>.json.unreadable, then .unreadable-2 and on, never
#   one taken - and the app goes on without it; the window says which file and
#   where it is kept, once.
# - Unreadable for now (the disk said no: an I/O error, a permission): it may
#   be fine once the disk answers, so it is left where it is, and nothing is
#   written over it until it can be read again.

# What a file set aside has added to its name.
SET_ASIDE = ".unreadable"
DAMAGED, UNREADABLE, MISSING = "damaged", "unreadable", "missing"

# What the window has yet to say about the app's own files (take_notices).
_notices_lock = threading.Lock()
_notices: list[str] = []
# The files said once already to be unreadable for now, this run.
_told_unreadable: set[str] = set()


def _tell(text: str) -> None:
    with _notices_lock:
        _notices.append(text)


def _tell_once(path, text: str) -> None:
    with _notices_lock:
        if str(path) in _told_unreadable:
            return
        _told_unreadable.add(str(path))
        _notices.append(text)


def take_notices() -> list[str]:
    """What the window has to say about the app's own files - one set aside,
    one that couldn't be read - and hasn't yet: each is given once."""
    with _notices_lock:
        found = list(_notices)
        _notices.clear()
    return found


def has_notices() -> bool:
    with _notices_lock:
        return bool(_notices)


def _load(path):
    """(what `path` holds, read as JSON, None, "") - or (None, DAMAGED, why) for a
    file that isn't JSON, (None, UNREADABLE, why) for one the disk couldn't give
    just now, and (None, MISSING, "") for one that isn't there. The bytes are read
    first and decoded after, so that one is never taken for the other."""
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return None, MISSING, ""
    except OSError as error:
        return None, UNREADABLE, error.strerror or str(error)
    try:
        return safejson.loads(raw.decode("utf-8")), None, ""
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        return None, DAMAGED, str(error)


def _set_aside(path) -> Path:
    """Move a damaged file of the app's own out of the way, beside where it was,
    under the first name of `<name>.unreadable`, `<name>.unreadable-2`... that
    isn't taken: what was there is never written over. Returns where it is kept.
    Raises OSError if it can't be moved."""
    path = config.own(path)
    number = 1
    while True:
        aside = config.own(path.with_name(
            path.name + SET_ASIDE + ("" if number == 1 else f"-{number}")))
        number += 1
        try:
            # A hard link fails if the name is taken, where a rename would
            # replace what is there.
            os.link(path, aside, follow_symlinks=False)
        except FileExistsError:
            continue
        except OSError:
            # A file system without hard links: the name is looked at first.
            if os.path.lexists(aside):
                continue
            os.rename(path, aside)
        else:
            path.unlink()
        atomic.sync_folder(path.parent)
        return aside


# Settings as loaded from a settings.json the disk couldn't give: the defaults,
# marked so that saving them doesn't write over the file (save_app_settings).
NOT_READ_KEY = "_not_read"
_settings_lock = threading.Lock()


def load_app_settings() -> dict:
    config.ensure_data_dir()
    with _settings_lock:
        settings, problem, why = _load(config.APP_SETTINGS_FILE)
        if problem == UNREADABLE:
            _tell_once(config.APP_SETTINGS_FILE, (
                f"The app's settings couldn't be read ({config.APP_SETTINGS_FILE}: {why}). "
                "It goes on with its defaults for now - nothing is sent anywhere - and "
                "won't save over the file until it can be read again."))
            return dict(DEFAULT_APP_SETTINGS, **{NOT_READ_KEY: True})
        if problem == DAMAGED or (problem is None and not isinstance(settings, dict)):
            # Damaged, or edited into another shape (a list, a string): kept
            # aside, never written over by the next save.
            try:
                aside = _set_aside(config.APP_SETTINGS_FILE)
            except OSError as error:
                _tell_once(config.APP_SETTINGS_FILE, (
                    f"The app's settings couldn't be read ({config.APP_SETTINGS_FILE} is "
                    f"damaged), nor put aside ({error.strerror or error}). The app goes on "
                    "with its defaults - nothing is sent anywhere - and won't save over "
                    "the file."))
                return dict(DEFAULT_APP_SETTINGS, **{NOT_READ_KEY: True})
            _tell(
                f"The app's settings couldn't be read: {config.APP_SETTINGS_FILE} is "
                f"damaged. It is kept as {aside}, and the app starts again from its "
                "defaults: nothing is sent anywhere until it is allowed again in "
                "Settings → Privacy.")
            return dict(DEFAULT_APP_SETTINGS)
    if problem == MISSING:
        return dict(DEFAULT_APP_SETTINGS)
    merged = dict(DEFAULT_APP_SETTINGS)
    merged.update(settings)
    # The AI's key lives in the keyring (core.ai); one written here before
    # that was so is never read back, and goes the next time this is saved.
    merged.pop("ai_api_key", None)
    return merged


def save_app_settings(settings: dict) -> None:
    """Write settings.json - never with a password written into the AI
    endpoint's address. Settings refuses such an address (netguard.problem),
    and nothing sends one, but a file saved from before it did, or by any
    window that loaded it and saves its own choices, would otherwise go on
    holding the password in plain text. What is left - the user name, if any -
    is still refused, and says how to put it right.

    Settings loaded while settings.json couldn't be read (NOT_READ_KEY) are
    the defaults, not what the file holds: they aren't saved over it."""
    if settings.get(NOT_READ_KEY):
        return
    config.ensure_data_dir()
    if isinstance(settings.get(AI_ENDPOINT), str):
        settings = dict(settings, **{AI_ENDPOINT: netguard.without_password(
            settings[AI_ENDPOINT])})
    atomic.write_json(config.own(config.APP_SETTINGS_FILE), settings)


def make_video_id(kind: str, path, title_idx=None) -> str:
    h = hashlib.sha1()
    h.update(kind.encode("utf-8"))
    h.update(b"|")
    h.update(str(Path(path).resolve()).encode("utf-8"))
    if title_idx is not None:
        h.update(b"|")
        h.update(str(title_idx).encode("utf-8"))
    return h.hexdigest()[:16]


def default_library(root=None) -> dict:
    return {
        "settings": {
            "library_root": str(Path(root).resolve()) if root else None,
            "min_bluray_title_seconds": config.DEFAULT_MIN_BLURAY_TITLE_SECONDS,
        },
        "videos": {},
    }


def _normalize(data: dict) -> dict:
    data.setdefault("settings", {})
    data["settings"].setdefault("library_root", None)
    data["settings"].setdefault(
        "min_bluray_title_seconds", config.DEFAULT_MIN_BLURAY_TITLE_SECONDS
    )
    if data["settings"]["min_bluray_title_seconds"] == config.LEGACY_MIN_BLURAY_TITLE_SECONDS:
        data["settings"]["min_bluray_title_seconds"] = config.DEFAULT_MIN_BLURAY_TITLE_SECONDS
    data.setdefault("videos", {})
    return data


def _file_for_root(root) -> Path:
    digest = hashlib.sha1(as_stored(root).encode("utf-8")).hexdigest()[:16]
    return config.LIBRARIES_DIR / f"{digest}.json"


def _read_json(path: Path):
    """What `path` holds, or None if it can't be read for any reason: for a
    backup, which is only listed when it can be."""
    return _load(path)[0]


def migrate_legacy_library() -> None:
    """One-time move of the old single-file layout into the new per-folder
    layout, so upgrading the app doesn't lose anyone's existing data.

    The old file is only ever moved, never deleted unread: one the disk can't
    give now is left for the next start, a damaged one is set aside
    (_set_aside), and one whose library has a record of its own already - an
    older version of the app was run after the move, and wrote it again - is
    kept as a backup and restored into that library (restore_backup), so a
    name given in either is kept and both are there to go back to.
    """
    legacy = config.LEGACY_LIBRARY_FILE
    data, problem, why = _load(legacy)
    if problem == MISSING:
        return
    if problem == UNREADABLE:
        _tell_once(legacy, (
            f"The older library file {legacy} couldn't be read ({why}). It is left as "
            "it is, and taken into the libraries once it can be read."))
        return
    tree = _tree_from_raw(data, legacy) if problem is None else None
    if tree is None:
        if (problem is None and isinstance(data, dict)
                and not data.get("videos") and not data.get(NESTED_KEY)):
            # A library from before any folder was scanned: nothing in it to keep.
            config.own(legacy).unlink(missing_ok=True)
            return
        try:
            aside = _set_aside(legacy)
        except OSError as error:
            _tell_once(legacy, (
                f"The older library file {legacy} couldn't be read, nor put aside "
                f"({error.strerror or error}). It is left as it is."))
            return
        _tell(f"The older library file {legacy} couldn't be read: it is damaged. It is "
              f"kept as {aside}, and the libraries go on without it.")
        return

    config.ensure_data_dir()
    root = tree["root"]
    target = _file_for_root(root)
    if not target.exists():
        try:
            config.own(legacy).replace(config.own(target))
        except OSError as error:
            _tell_once(legacy, (
                f"The older library file {legacy} couldn't be moved into the libraries "
                f"({error.strerror or error}). It is left as it is, and tried again at the "
                "next start."))
        return
    # Deleted only once it is kept as a backup: a backup that couldn't be written
    # (the disk full, a permission) leaves it where it is, and the app starts.
    try:
        kept = _backup({"path": legacy}, "upgraded", name=target.stem)
        if kept is None:
            return          # gone meanwhile: nothing to keep
        config.own(legacy).unlink()
    except OSError as error:
        _tell_once(legacy, (
            f"The older library file {legacy} was found beside the record of {root}, "
            f"but couldn't be kept as a backup ({error.strerror or error}). It is left as "
            "it is, and tried again at the next start."))
        return
    try:
        restore_backup(kept)
    except (OSError, ValueError) as error:
        # Never a start that fails for it: the file is safe among the backups.
        _tell(f"An older library file ({legacy.name}) was found beside the record of "
              f"{root}, and kept as a backup, but couldn't be restored into it "
              f"({error}). File → Restore Library… lists it.")
        return
    _tell(
        f"An older library file ({legacy.name}, from before each library had a file of "
        f"its own) was found beside the record of {root}. The videos only it had are in "
        "that library now, and a video both had kept whichever copy was further along. "
        "The older file, and the library as it was before, are kept as backups: File → "
        "Restore Library… lists them.")


# --- libraries -----------------------------------------------------------------
#
# A video's titles and chapters belong to the video, not to whichever library
# it was named in. So libraries that overlap - MusicVids, and VELVETINE inside
# it - share one file: the outermost folder's, holding every video under it,
# with each nested library's own settings (hidden folders, playlists, locked
# and private) kept beside its own in NESTED_KEY. A file is a "tree".
#
# A library is loaded as a view of its tree: its own settings, and the
# videos under its folder. Adding a folder that holds libraries already
# folds their trees into its own; adding one inside a library shows that
# library's videos from it, named already; forgetting a nested library
# leaves its videos to the library around it, so adding it again finds
# them all there.
#
# Two views of the same videos can be open at once (both libraries on the
# shelf). Saving writes only what the saved view changed since it was
# loaded, so an older copy in the other view can't undo it.

NESTED_KEY = "nested_libraries"
BACKUP_DIR = "backups"
# On a library as loaded, never stored: each video as it was loaded (the
# cache's own copy, which is never changed in place), so that saving writes
# only the videos this copy changed.
LOADED_KEY = "_loaded"

_lock = threading.RLock()
# Library file path -> ((mtime, size), tree): reread only when it changes.
_cache: dict[str, tuple[tuple, dict | None]] = {}
# Library files the disk couldn't give when last asked, by path: nothing is
# written over them, or removed, until they can be read (Unreadable).
_unreadable: dict[str, str] = {}
# Bumped whenever a tree is written or reread, for flagged_roots().
_generation = 0
_flagged: tuple = (None, -1, [])


def _norm(root) -> str:
    """A folder as libraries are stored by: absolute, its links resolved.

    A library's own folder, as stored, is that already, and isn't resolved
    again: resolving looks at every folder along the path, and on a network
    share that has gone each look can take a minute - or, mounted "hard",
    never come back. Loading or saving a library must not wait on its disk.
    """
    stored = as_stored(root)
    with _lock:
        if any(stored in tree["libraries"] for tree in _trees()):
            return stored
    # Never with the lock held: the folder may be on a share that has gone,
    # and every other look at the libraries would wait on it too.
    return str(Path(root).resolve())


def as_stored(root) -> str:
    """A library's folder as it is stored, without looking at the disk: a
    stored library's as it is, anything else made absolute and tidied (no
    "..", no trailing "/") but its links as they are. For a folder that comes
    from what is stored - the library list, a backup, a catalog: it was
    resolved when it was first stored, and resolving it again would wait on
    its share."""
    root = str(root)
    with _lock:
        if any(root in tree["libraries"] for tree in _trees()):
            return root
    return os.path.normpath(os.path.abspath(root))


def _under(path, root) -> bool:
    """Whether `path` is `root` or somewhere inside it. Both are absolute
    and resolved already, so it's a matter of the strings - called for
    every video of a library whenever libraries are listed or loaded."""
    if not path or not root:
        return False
    path, root = str(path), str(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


is_under = _under


def _inside(root, outer) -> bool:
    """Whether `root` is strictly inside `outer`."""
    return root != outer and _under(root, outer)


def further_along(a: dict, b: dict) -> bool:
    """Whether video `a` is more identified than `b`."""
    sa, sb = naming.status(a), naming.status(b)
    return (sa.named, sa.fraction) > (sb.named, sb.fraction)


def _meta(data: dict) -> dict:
    """A library as stored beside its videos: everything but them, and
    nothing that only belongs to it as loaded."""
    return {key: copy.deepcopy(value) for key, value in data.items()
            if key != "videos" and not key.startswith("_")}


def _tree_from_raw(raw, path) -> dict | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("settings"), dict):
        return None
    root = raw["settings"].get("library_root")
    if not root:
        return None
    libraries = {root: {k: v for k, v in raw.items() if k not in ("videos", NESTED_KEY)}}
    for nested_root, meta in (raw.get(NESTED_KEY) or {}).items():
        if isinstance(meta, dict) and isinstance(meta.get("settings"), dict):
            meta["settings"]["library_root"] = nested_root
            libraries[nested_root] = meta
    videos = raw.get("videos") if isinstance(raw.get("videos"), dict) else {}
    return {"root": root, "libraries": libraries, "videos": videos, "path": path}


class Unreadable(OSError):
    """A library's file the disk couldn't give: it isn't written over, or
    removed, until it can be read again."""


def _whose(path, text: bytes = b"") -> str | None:
    """The library whose record `path` is, when it can be told: a folder whose
    file this is, named in what can still be read of it, or in a backup of it."""
    stem = Path(path).stem
    names = []
    for match in re.finditer(rb'"library_root"\s*:\s*("(?:[^"\\]|\\.)*")', text):
        try:
            names.append(json.loads(match.group(1)))
        except ValueError:
            continue
    folder = backup_dir()
    for backup in sorted(folder.glob(f"{stem}-*.json")) if folder.is_dir() else []:
        found = _tree_from_raw(_read_json(backup), backup)
        if found is not None:
            names.append(found["root"])
    for name in names:
        if isinstance(name, str) and hashlib.sha1(
                name.encode("utf-8")).hexdigest()[:16] == stem:
            return name
    return None


def _has_backup(path) -> bool:
    folder = backup_dir()
    return folder.is_dir() and any(folder.glob(f"{Path(path).stem}-*.json"))


def _damaged_record(path) -> None:
    """A library's file that isn't a library's record: set aside (_set_aside),
    and the window told which library it was and where the file is kept. The
    library is off the list; added again, it starts afresh, and never over
    this file."""
    try:
        text = Path(path).read_bytes()
    except OSError:
        text = b""
    root = _whose(path, text)
    which = f"The record of the library {root}" if root else (
        f"A library's record ({Path(path).name})")
    try:
        aside = _set_aside(path)
    except OSError as error:
        _unreadable[str(path)] = error.strerror or str(error)
        _tell_once(path, (
            f"{which} couldn't be read: the file is damaged, and couldn't be put "
            f"aside ({error.strerror or error}). Nothing is written over it."))
        return
    text = (f"{which} couldn't be read: the file is damaged. Nothing was written over "
            f"it: it is kept as {aside}. "
            + ("The library is off the list for now; added again, it is scanned afresh."
               if root else
               "Its library is off the list for now; added again, it is scanned afresh."))
    if _has_backup(path):
        text += (" File → Restore Library… has a backup of it, which brings back the "
                 "names and chapters it held then.")
    _tell(text)


def _trees() -> list[dict]:
    """Every stored tree, from the cache when its file hasn't changed. The
    trees are the cache's own: callers under the lock change them only
    to write them.

    A file that isn't a library's record is set aside (_damaged_record). One
    the disk can't give just now is left where it is, and is in _unreadable
    until it can be read: shown as it was last read, if it was this run, and
    never written over meanwhile."""
    global _generation
    config.ensure_data_dir()
    trees, seen = [], set()
    for path in sorted(config.LIBRARIES_DIR.glob("*.json")):
        key = str(path)
        seen.add(key)
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        except OSError as error:
            stamp, problem, why = None, UNREADABLE, error.strerror or str(error)
        else:
            stamp, problem, why = (stat.st_mtime_ns, stat.st_size), None, ""
        cached = _cache.get(key)
        if problem is None and (cached is None or cached[0] != stamp):
            raw, problem, why = _load(path)
            if problem == MISSING:
                _cache.pop(key, None)
                continue
            if problem is None:
                tree = _tree_from_raw(raw, path)
                if tree is None:
                    problem = DAMAGED
                else:
                    _cache[key] = (stamp, tree)
                    _generation += 1
        if problem == DAMAGED:
            _cache.pop(key, None)
            _damaged_record(path)
            _generation += 1
            continue
        if problem == UNREADABLE:
            _unreadable[key] = why
            _tell_once(path, (
                f"A library's record ({path}) couldn't be read just now: {why}. It is "
                "left as it is, and nothing is written over it until it can be read."))
        else:
            _unreadable.pop(key, None)
        if key in _cache and _cache[key][1] is not None:
            trees.append(_cache[key][1])
    folder = str(config.LIBRARIES_DIR)
    for key in [k for k in _cache if k not in seen and str(Path(k).parent) == folder]:
        del _cache[key]
        _generation += 1
    return trees


def _holder(trees, root) -> dict | None:
    """The tree `root` is in: the one whose folder it is, or is inside."""
    for tree in trees:
        if _under(root, tree["root"]):
            return tree
    return None


def _trees_inside(trees, root) -> list[dict]:
    return [tree for tree in trees if _inside(tree["root"], root)]


def _videos_of(tree, root) -> dict:
    """A tree's videos that are in `root`'s library: all of them for the
    tree's own, those under its folder for a nested one."""
    if root == tree["root"]:
        return tree["videos"]
    return {video_id: video for video_id, video in tree["videos"].items()
            if _under(video.get("path"), root)}


def _write(tree: dict) -> None:
    global _generation
    raw = dict(tree["libraries"][tree["root"]])
    raw["videos"] = tree["videos"]
    nested = {root: meta for root, meta in tree["libraries"].items() if root != tree["root"]}
    if nested:
        raw[NESTED_KEY] = nested
    config.ensure_data_dir()
    path = config.own(_file_for_root(tree["root"]))
    if str(path) in _unreadable:
        raise Unreadable(
            f"The record of the library {tree['root']} couldn't be read just now "
            f"({_unreadable[str(path)]}), so nothing was written over it. Try again "
            "once it can be read.")
    try:
        atomic.write_json(path, raw)
    except BaseException:
        # The cached tree may have been changed for this write: reread it.
        if tree.get("path") is not None:
            _cache.pop(str(tree["path"]), None)
        raise
    tree["path"] = path
    stat = path.stat()
    _cache[str(path)] = ((stat.st_mtime_ns, stat.st_size), tree)
    _generation += 1


def backup_dir() -> Path:
    return config.LIBRARIES_DIR / BACKUP_DIR


# Why a backup was made, as its file name says it, and in words.
BACKUP_REASONS = {
    "forgotten": "before a library in it was forgotten",
    "merged": "before it was folded into a library around it",
    "moved": "before it was moved",
    "restored": "before a backup was restored into it",
    "upgraded": "from the older single library file, when it was found beside this "
                "library's own",
}


def _backup(tree: dict, reason: str, name: str | None = None) -> Path | None:
    """A copy of a tree's file as it is, before it is folded into another,
    moved, restored into or has a library forgotten: nothing is ever only
    deleted (but by delete_everything, which means it). Named after the file,
    or `name`; returns where it is kept."""
    path = tree.get("path")
    if path is None or not Path(path).exists():
        return None
    config.make_own_folder(backup_dir())
    now = time.time_ns()
    seconds, micro = divmod(now // 1000, 1_000_000)
    stamp = time.strftime("%Y%m%d-%H%M%S", time.localtime(seconds)) + f"-{micro:06d}"
    kept = config.own(backup_dir() / f"{name or Path(path).stem}-{stamp}-{reason}.json")
    atomic.write_bytes(kept, Path(path).read_bytes())
    return kept


def list_backups() -> list[dict]:
    """Every backup, newest first: {"path", "when" (seconds since the
    epoch), "reason" (in words), "root", "libraries" (roots), "videos"}."""
    with _lock:
        folder = backup_dir()
        found = []
        for path in folder.glob("*.json") if folder.is_dir() else []:
            tree = _tree_from_raw(_read_json(path), path)
            if tree is None:
                continue
            parts = path.stem.split("-")
            reason = parts[-1] if parts[-1] in BACKUP_REASONS else ""
            try:
                when = time.mktime(time.strptime(f"{parts[-4]}-{parts[-3]}", "%Y%m%d-%H%M%S"))
                when += int(parts[-2]) / 1_000_000
            except (IndexError, ValueError):
                when = path.stat().st_mtime
            found.append({
                "path": path, "when": when, "reason": BACKUP_REASONS.get(reason, ""),
                "root": tree["root"], "libraries": sorted(tree["libraries"]),
                "videos": tree["videos"],
            })
    found.sort(key=lambda backup: backup["when"], reverse=True)
    return found


def restore_backup(path) -> list[str]:
    """Bring back the libraries and videos in a backup; returns the
    libraries it held. Nothing here now is lost: a library still here keeps
    its settings, a video still here keeps whichever copy is further along,
    and the library file it goes into is backed up first."""
    with _lock:
        incoming = _tree_from_raw(_read_json(path), None)
        if incoming is None:
            raise ValueError(f"{Path(path).name} isn't a library backup")
        root = as_stored(incoming["root"])
        trees = _trees()
        holder = _holder(trees, root)
        absorbed = []
        if holder is None:
            absorbed = _trees_inside(trees, root)
            holder = {"root": root, "libraries": {}, "videos": {}, "path": None}
            _absorb(holder, absorbed)
        else:
            _backup(holder, "restored")
        for library_root, meta in incoming["libraries"].items():
            holder["libraries"].setdefault(library_root, meta)
        _absorb(holder, [{"libraries": {}, "videos": incoming["videos"]}], backup=False)
        _write(holder)
        for old in absorbed:
            _remove(old)
        return sorted(incoming["libraries"])


def delete_backup(path) -> None:
    """Delete one backup, for good."""
    path = Path(path)
    if path.parent.resolve() != backup_dir().resolve() or path.suffix != ".json":
        raise ValueError(f"{path} isn't a library backup")
    config.own(path).unlink(missing_ok=True)


def erase_plan(root) -> dict:
    """What erasing a library deletes: {"videos": every video under its
    folder, "libraries": it and those inside it, "shared_with": the library
    around it, whose copies go too, "backups": how many backups hold some
    of it}."""
    root = _norm(root)
    with _lock:
        tree = _holder(_trees(), root)
        if tree is None:
            return {"videos": {}, "libraries": [], "shared_with": None, "backups": 0}
        around = [r for r in tree["libraries"] if _inside(root, r)]
        backups = sum(1 for backup in list_backups()
                      if any(_under(r, root) for r in backup["libraries"])
                      or any(_under(v.get("path"), root) for v in backup["videos"].values()))
        return {
            "videos": copy.deepcopy(_videos_of(tree, root)),
            "libraries": sorted(r for r in tree["libraries"] if _under(r, root)),
            "shared_with": max(around, key=len) if around else None,
            "backups": backups,
        }


def _erase_from(tree: dict, root: str) -> bool:
    """Take everything at or under `root` out of a tree; whether it held
    anything there."""
    videos = _videos_of(tree, root)
    gone = [r for r in tree["libraries"] if _under(r, root)]
    for r in gone:
        del tree["libraries"][r]
    for video_id in list(videos):
        tree["videos"].pop(video_id, None)
    return bool(gone or videos)


def erase_library(root) -> list[str]:
    """Delete everything recorded about a library, for good: it, the
    libraries inside it, and every video under its folder - from a library
    around it too, which shares them, and from every backup, so nothing can
    bring them back. Returns the ids of the videos erased.

    Only this app's records go. The library's folder and everything in it
    are never touched (config.own refuses anything outside the data folder).
    """
    root = _norm(root)
    with _lock:
        tree = _holder(_trees(), root)
        erased = list(_videos_of(tree, root)) if tree is not None else []
        if tree is not None:
            _erase_from(tree, root)
            if tree["root"] in tree["libraries"]:
                _write(tree)
            else:
                _remove(tree)
        folder = backup_dir()
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else []:
            backup = _tree_from_raw(_read_json(path), path)
            if backup is None or not _erase_from(backup, root):
                continue
            if backup["root"] not in backup["libraries"]:
                config.own(path).unlink(missing_ok=True)
                continue
            raw = dict(backup["libraries"][backup["root"]], videos=backup["videos"])
            nested = {r: m for r, m in backup["libraries"].items() if r != backup["root"]}
            if nested:
                raw[NESTED_KEY] = nested
            atomic.write_json(config.own(path), raw)
        return erased


def delete_everything() -> None:
    """Delete every library's stored data, and every backup of it, for
    good: nothing is kept to restore. App settings stay."""
    global _generation
    with _lock:
        config.ensure_data_dir()
        for path in config.LIBRARIES_DIR.glob("*.json*"):
            config.own(path).unlink(missing_ok=True)
        folder = backup_dir()
        if folder.is_dir():
            for path in folder.glob("*.json*"):
                config.own(path).unlink(missing_ok=True)
        config.own(config.LEGACY_LIBRARY_FILE).unlink(missing_ok=True)
        _cache.clear()
        _unreadable.clear()
        _generation += 1


def _remove(tree: dict) -> None:
    global _generation
    path = tree.get("path")
    if path is None:
        return
    if str(path) in _unreadable:
        raise Unreadable(f"{path} couldn't be read just now ({_unreadable[str(path)]}), "
                         "so it was left where it is.")
    config.own(path).unlink(missing_ok=True)
    _cache.pop(str(path), None)
    _generation += 1


def _locked_here(tree: dict, video: dict) -> bool:
    """Whether a video is locked where it is in `tree`: by its own flag, or
    by a library set locked as a whole that holds it."""
    if video.get(protection.LOCKED):
        return True
    path = video.get("path")
    return any(
        (meta.get("settings") or {}).get(protection.LOCKED) and _under(path, root)
        for root, meta in tree["libraries"].items()
    )


def _absorb(into: dict, trees, prefer_incoming: bool = False, backup: bool = True) -> None:
    """Fold trees into `into`, which holds their folders. A video both
    have keeps the copy further along - unless `into`'s is locked, which
    nothing changes, a backup or a moved copy included."""
    for tree in trees:
        if backup:
            _backup(tree, "merged")
        for root, meta in tree["libraries"].items():
            into["libraries"].setdefault(root, meta)
        for video_id, video in tree["videos"].items():
            mine = into["videos"].get(video_id)
            if mine is not None and _locked_here(into, mine):
                continue
            if mine is None or further_along(video, mine) or (
                prefer_incoming and not further_along(mine, video)
            ):
                into["videos"][video_id] = video


def load_library_for_root(root) -> dict:
    """The library for this folder: its settings, and the videos under it
    with all that's known of them - from the library around it if it is
    nested in one, or from the libraries inside it it if holds some. A
    fresh empty one if the app has never seen the folder."""
    root = _norm(root)
    with _lock:
        trees = _trees()
        holder = _holder(trees, root)
        if holder is not None:
            meta = holder["libraries"].get(root)
            videos = _videos_of(holder, root)
        else:
            meta, videos = None, {}
            for tree in _trees_inside(trees, root):
                for video_id, video in tree["videos"].items():
                    videos.setdefault(video_id, video)
        data = copy.deepcopy({**(meta or default_library(root)), "videos": videos})
    data = _normalize(data)
    data["settings"]["library_root"] = root
    data[LOADED_KEY] = dict(videos)
    return data


def refuse_if_unreadable(root) -> None:
    """Raise Unreadable if a library at `root` would be saved over a record the
    disk couldn't give just now: a scan of it would find nothing it could keep,
    and must not start afresh over what that record may still hold."""
    root = _norm(root)
    with _lock:
        holder = _holder(_trees(), root)
        path = str(holder["path"]) if holder is not None else str(_file_for_root(root))
        if path in _unreadable:
            raise Unreadable(
                f"The record of the library {root} couldn't be read just now "
                f"({_unreadable[path]}), so it isn't scanned afresh over it. Try again "
                "once it can be read.")


def has_library(root) -> bool:
    """Whether this folder is a library of its own (not only inside one)."""
    root = as_stored(root)
    with _lock:
        return any(root in tree["libraries"] for tree in _trees())


def save_library(data: dict) -> None:
    """Store a library: its settings, and each of its videos it changed
    since it was loaded - so another library's newer copy of a video the
    two share is never overwritten with this one's older copy."""
    root = _norm(data["settings"]["library_root"])
    with _lock:
        trees = _trees()
        tree = _holder(trees, root)
        absorbed = []
        if tree is None:
            # A new outermost folder: any libraries inside it join it.
            absorbed = _trees_inside(trees, root)
            tree = {"root": root, "libraries": {}, "videos": {}, "path": None}
            _absorb(tree, absorbed)
        tree["libraries"][root] = _meta(data)
        tree["libraries"][root]["settings"]["library_root"] = root
        loaded = data.get(LOADED_KEY) or {}
        videos = data["videos"]
        now = {}
        for video_id, video in videos.items():
            before = loaded.get(video_id)
            if before is None or before != video:
                tree["videos"][video_id] = now[video_id] = copy.deepcopy(video)
            else:
                now[video_id] = before
        for video_id in loaded:
            if video_id not in videos:
                tree["videos"].pop(video_id, None)
        _write(tree)
        for old in absorbed:
            _remove(old)
    data[LOADED_KEY] = now


def mark_saved(data: dict, video_id: str) -> None:
    """This library's copy of a video is the stored one (another library
    on the shelf saved it), so it isn't written again as a change."""
    if video_id in data["videos"]:
        data.setdefault(LOADED_KEY, {})[video_id] = copy.deepcopy(data["videos"][video_id])


def list_libraries():
    """Returns [{"root": str, "video_count": int, "network_uri": str | None,
    "locked": bool, "private": bool, "within": str | None}, ...] for every
    library, newest-scanned first. `within` is the library a nested one is
    inside, whose titles and chapters it shares.
    """
    with _lock:
        libraries = []
        for tree in _trees():
            try:
                mtime = Path(tree["path"]).stat().st_mtime
            except OSError:
                mtime = 0.0
            roots = list(tree["libraries"])
            for root, meta in tree["libraries"].items():
                settings = meta.get("settings") or {}
                around = [other for other in roots if _inside(root, other)]
                libraries.append({
                    "root": root,
                    "video_count": len(_videos_of(tree, root)),
                    "network_uri": settings.get("network_uri"),
                    "locked": bool(settings.get("locked")),
                    "private": bool(settings.get("private")),
                    "within": max(around, key=len) if around else None,
                    "mtime": mtime,
                })
    libraries.sort(key=lambda lib: (lib["mtime"], -len(lib["root"])), reverse=True)
    return libraries


def overlap(root) -> dict:
    """How a folder about to be added meets the libraries there are:
    {"is_library": bool, "within": the library it's inside or None,
    "contains": [the outermost libraries inside it]}."""
    root = _norm(root)
    with _lock:
        trees = _trees()
        holder = _holder(trees, root)
        within = None
        if holder is not None:
            around = [r for r in holder["libraries"] if _under(root, r) and r != root]
            within = max(around, key=len) if around else None
            contains = [r for r in holder["libraries"] if _inside(r, root)]
        else:
            contains = [r for tree in _trees_inside(trees, root) for r in tree["libraries"]]
        outermost = [r for r in contains if not any(_inside(r, o) for o in contains)]
        return {
            "is_library": holder is not None and root in holder["libraries"],
            "within": within,
            "contains": sorted(outermost),
        }


def forget_plan(root) -> dict:
    """What forgetting a library would do: {"videos": its videos,
    "lost": those no other library holds, which go with it, "kept_by":
    the libraries that keep the rest}."""
    root = _norm(root)
    with _lock:
        for tree in _trees():
            if root not in tree["libraries"]:
                continue
            videos = _videos_of(tree, root)
            others = [r for r in tree["libraries"] if r != root]
            if root != tree["root"]:
                around = [r for r in others if _inside(root, r)]
                return {"videos": copy.deepcopy(videos), "lost": {},
                        "kept_by": [max(around, key=len)] if around else others[:1]}
            outer = [r for r in others if not any(_inside(r, o) for o in others)]
            lost = {video_id: video for video_id, video in videos.items()
                    if not any(_under(video.get("path"), r) for r in outer)}
            return {"videos": copy.deepcopy(videos), "lost": copy.deepcopy(lost),
                    "kept_by": sorted(outer)}
        return {"videos": {}, "lost": {}, "kept_by": []}


def delete_library(root) -> None:
    """Forget a library: its settings, and the videos no other library
    holds. A nested one's videos stay with the library around it; the
    libraries inside a forgotten one stand on their own. Media files are
    never touched, and the file as it was is kept in backups/.
    """
    root = _norm(root)
    with _lock:
        for tree in _trees():
            if root not in tree["libraries"]:
                continue
            _backup(tree, "forgotten")
            del tree["libraries"][root]
            if root != tree["root"]:
                _write(tree)
                return
            remaining = tree["libraries"]
            outer = [r for r in remaining if not any(_inside(r, o) for o in remaining)]
            for new_root in outer:
                _write({
                    "root": new_root,
                    "libraries": {r: m for r, m in remaining.items() if _under(r, new_root)},
                    "videos": _videos_of({"root": None, "videos": tree["videos"]}, new_root),
                    "path": None,
                })
            _remove(tree)
            return


def move_libraries(old_root, transform, prefer_incoming: bool = True) -> str:
    """Move the library at `old_root` - with the libraries inside it and
    all their videos - to wherever `transform` puts them. `transform`
    takes and returns {"root", "libraries", "videos"} (a copy: it may
    change it as it likes). Returns the new root. The old file is kept in
    backups/.

    Where the new folder is already known - inside another library, or
    holding some - the moved libraries join it, a video both have keeping
    the moved copy unless the other is further along.
    """
    old_root = _norm(old_root)
    with _lock:
        trees = _trees()
        tree = _holder(trees, old_root)
        if tree is None or old_root not in tree["libraries"]:
            raise KeyError(old_root)
        _backup(tree, "moved")
        whole = old_root == tree["root"]
        bundle = copy.deepcopy({
            "root": old_root,
            "libraries": {r: m for r, m in tree["libraries"].items() if _under(r, old_root)},
            "videos": _videos_of(tree, old_root),
        })
        moved = transform(bundle)
        new_root = as_stored(moved["root"])
        if whole:
            _remove(tree)
        else:
            for r in bundle["libraries"]:
                del tree["libraries"][r]
            for video_id in bundle["videos"]:
                tree["videos"].pop(video_id, None)
            _write(tree)

        trees = _trees()
        holder = _holder(trees, new_root)
        absorbed = []
        if holder is None:
            absorbed = _trees_inside(trees, new_root)
            holder = {"root": new_root, "libraries": {}, "videos": {}, "path": None}
            _absorb(holder, absorbed)
        for r, meta in moved["libraries"].items():
            mine = holder["libraries"].get(r)
            holder["libraries"][r] = meta if mine is None else {**mine, **meta}
        _absorb(holder, [{"libraries": {}, "videos": moved["videos"]}], prefer_incoming,
                backup=False)
        _write(holder)
        for old in absorbed:
            _remove(old)
        return new_root


def outermost_library(root) -> str | None:
    """The outermost library of the tree a library is in."""
    root = _norm(root)
    with _lock:
        tree = _holder(_trees(), root)
        return tree["root"] if tree is not None else None


def merge_overlapping() -> int:
    """Fold libraries stored apart that overlap - from before they were
    kept together - into the outermost one's file; returns how many were
    folded in. A video both had keeps the copy further along."""
    with _lock:
        trees = sorted(_trees(), key=lambda tree: len(tree["root"]))
        gone, folded = set(), 0
        for outer in trees:
            if id(outer) in gone:
                continue
            inner = [tree for tree in trees
                     if id(tree) not in gone and _inside(tree["root"], outer["root"])]
            if not inner:
                continue
            _absorb(outer, inner)
            _write(outer)
            for tree in inner:
                _remove(tree)
                gone.add(id(tree))
            folded += len(inner)
        return folded


def flagged_roots() -> list[tuple[str, dict]]:
    """(root, settings) for every library set locked or private as a whole.
    Such a library covers its videos wherever they're seen from - in a
    library around it too (see protection)."""
    global _flagged
    with _lock:
        folder = str(config.LIBRARIES_DIR)
        if _flagged[0] != folder or _flagged[1] != _generation:
            if _flagged[0] != folder:
                _trees()
            flagged = [
                (root, meta["settings"]) for tree in _trees()
                for root, meta in tree["libraries"].items()
                if (meta.get("settings") or {}).get("locked")
                or (meta.get("settings") or {}).get("private")
            ]
            _flagged = (folder, _generation, flagged)
        return _flagged[2]
