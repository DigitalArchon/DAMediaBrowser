# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Saving a video's chapters as a file for another tool.

The format follows the file type picked in the save dialog; where the
last one was saved is remembered, so a run of videos goes to one folder.
Nothing is ever saved into a library (core.chapter_export says why).

The folder chosen may be on a network share, so it is looked at and written
to off the GUI thread (gui.off_window), the work watched (disk.watched): a
share that stops answering is given up on, and a save cancelled or given up
on never lands later.
"""

from __future__ import annotations

from pathlib import Path

from mediabrowser.core import atomic, chapter_export, disk, store
from mediabrowser.gui import file_dialogs, off_window, plain

# Where exports went last, so the next starts there. An app setting.
EXPORT_FOLDER_SETTING = "export_folder"
# Which chapter format was picked last.
CHAPTER_FORMAT_SETTING = "chapter_export_format"


def last_folder() -> Path:
    """Where the last export went, if it answers: it may be on a share that
    has gone (disk.start_folder)."""
    saved = store.load_app_settings().get(EXPORT_FOLDER_SETTING)
    return Path(disk.start_folder(saved)) if saved else Path.home()


def remember_folder(folder) -> None:
    settings = store.load_app_settings()
    settings[EXPORT_FOLDER_SETTING] = str(folder)
    store.save_app_settings(settings)


def _filter(fmt: str) -> str:
    suffix = chapter_export.SUFFIXES[fmt]
    return f"{chapter_export.LABELS[fmt]} (*{suffix})"


def library_roots() -> list[str]:
    return [known["root"] for known in store.list_libraries()]


def save_to(parent, title: str, words: str, path, write):
    """`write(cancel)` - which writes to the user's `path` and puts nothing in
    place once `cancel` is set - off the GUI thread, watched: its result.
    Raises off_window.Cancelled on Cancel, off_window.Busy while another is
    under way, disk.ShareGone when the share stopped answering, and whatever
    `write` raised."""
    folder = str(Path(path).expanduser().parent)

    def work(cancel):
        try:
            return disk.watched(folder, lambda _watch, stop: write(stop), cancel)
        except atomic.CalledOff:
            raise off_window.Cancelled() from None

    return off_window.run(parent, title, words, work)


def export_chapters(parent, video_id: str, video: dict) -> str | None:
    """Ask where, and save the video's chapters there. Returns what to say
    in the status bar, or None if nothing was saved."""
    settings = store.load_app_settings()
    fmt = settings.get(CHAPTER_FORMAT_SETTING)
    if fmt not in chapter_export.FORMATS:
        fmt = chapter_export.MKVMERGE
    filters = [_filter(f) for f in chapter_export.FORMATS]
    default = last_folder() / chapter_export.default_name(video, fmt)
    path, chosen = file_dialogs.save_file_name(
        parent, "Export Chapters", str(default), ";;".join(filters), _filter(fmt)
    )
    if not path:
        return None
    fmt = chapter_export.FORMATS[filters.index(chosen)] if chosen in filters else (
        chapter_export.format_for(path) or fmt
    )
    if chapter_export.format_for(path) != fmt:
        path += chapter_export.SUFFIXES[fmt]
    roots = library_roots()
    try:
        saved = save_to(
            parent, "Export Chapters", f"Saving the chapters to {Path(path).name}…", path,
            lambda cancel: chapter_export.export(video, fmt, path, roots, video_id,
                                                 cancel=cancel))
    except off_window.Cancelled:
        return "Export Chapters cancelled - nothing was saved."
    except off_window.Busy as exc:
        return str(exc)
    except chapter_export.ExportError as exc:
        plain.warning(parent, "Export Chapters", str(exc))
        return None
    except (OSError, disk.ShareGone) as exc:
        plain.critical(parent, "Export failed", f"Couldn't write the chapters: {exc}")
        return None
    settings = store.load_app_settings()
    settings[CHAPTER_FORMAT_SETTING] = fmt
    settings[EXPORT_FOLDER_SETTING] = str(saved.parent)
    store.save_app_settings(settings)
    return (f"{len(video['chapters'])} chapter(s) saved as "
            f"{chapter_export.LABELS[fmt]} to {saved}.")
