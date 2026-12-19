# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Whether a video's chapters are identified yet."""

import pytest

from mediabrowser.core import naming


def video(titles, duration=3600.0):
    return {"duration": duration, "chapters": [{"title": t} for t in titles]}


class TestPlaceholders:
    @pytest.mark.parametrize("title", [
        None, "", "  ", "Chapter 01", "chapter 1", "Ch. 3", "Scene 12", "Title 2", "07",
        "(01)00:00:00:000", "00:12:34.000", "1:02:03", "Track-4", "Chapitre 5",
    ])
    def test_these_are_only_numbers(self, title):
        assert naming.is_placeholder(title)

    @pytest.mark.parametrize("title", [
        "Kagenami", "Song 4", "Song 3 (VELVETINE x Iron Orchard)", "7 no Uta",
        "Intro to MIZUKUMO", "Chapter 01 - Opening", "Tsuki Tsuki☆Evening", "1999",
    ])
    def test_these_are_names(self, title):
        assert not naming.is_placeholder(title)


class TestStatus:
    def test_every_chapter_named(self):
        s = naming.status(video(["A", "B"]))
        assert (s.state, s.named, s.total, s.needs_work) == (naming.NAMED, 2, 2, False)
        assert s.describe() == "All named"

    def test_placeholders_dont_count(self):
        s = naming.status(video(["Chapter 01", "Kagenami", None]))
        assert (s.state, s.named) == (naming.PARTLY, 1)
        assert s.describe() == "1 of 3 named" and s.needs_work

    def test_nothing_named(self):
        assert naming.status(video(["Chapter 01", "Chapter 02"])).state == naming.UNNAMED

    def test_a_long_single_chapter_needs_splitting(self):
        long = naming.status(video([None], duration=5400.0))
        assert (long.state, long.needs_work, long.describe()) == (naming.UNSPLIT, True, "Not split")

    def test_a_short_one_named_only_after_its_file_is_unverified(self):
        clip = video(["Kagenami"], duration=240.0)
        clip["chapters"][0]["source"] = naming.FILENAME_SOURCE
        s = naming.status(clip)
        assert (s.state, s.needs_work, s.describe()) == (naming.UNVERIFIED, True, "Unverified")
        clip["chapters"][0]["source"] = "manual"
        s = naming.status(clip)
        assert (s.state, s.needs_work, s.describe()) == (naming.SINGLE, False, "—")

    def test_fraction_orders_least_named_first(self):
        order = sorted(
            [video(["A", "B"]), video([None], 5400.0), video(["A", None]), video([None], 60.0)],
            key=lambda v: naming.status(v).fraction,
        )
        assert [naming.status(v).state for v in order] == [
            naming.UNSPLIT, naming.PARTLY, naming.UNVERIFIED, naming.NAMED,
        ]


class TestNamedAfterTheFile:
    def test_a_single_chapter_takes_the_file_name_cleaned(self):
        from mediabrowser.core import library, utils

        data = {"videos": {
            "clip": {"display_name": "03. VELVETINE - OVERDRIVER!  [4K 50fps]",
                     "duration": 240.0, "chapters": [{"title": None, "source": "auto-numbered"}]},
            "named": {"display_name": "x", "duration": 240.0,
                      "chapters": [{"title": "Kept", "source": "manual"}]},
            "two": {"display_name": "y", "duration": 600.0,
                    "chapters": [{"title": None}, {"title": None}]},
            "extra": {"type": "bluray", "display_name": "Disc - Title 3", "duration": 60.0,
                      "chapters": [{"title": None, "source": "auto-numbered"}]},
        }}
        for video in data["videos"].values():
            video.setdefault("type", "file")
        assert library.name_single_chapters(data) == 1
        clip = data["videos"]["clip"]["chapters"][0]
        assert clip == {"title": "VELVETINE - OVERDRIVER!", "source": naming.FILENAME_SOURCE}
        assert data["videos"]["named"]["chapters"][0]["title"] == "Kept"
        assert data["videos"]["extra"]["chapters"][0]["title"] is None, "not a Blu-ray title"
        assert utils.matches_search(data["videos"]["clip"], data["videos"]["clip"]["chapters"],
                                    "overdriver")
        # Renamed, it follows; run again, nothing more to do.
        data["videos"]["clip"]["display_name"] = "Overdriver!!"
        assert library.name_single_chapters(data) == 1
        assert clip["title"] == "Overdriver!!"
        assert library.name_single_chapters(data) == 0

    def test_splitting_doesnt_hand_the_whole_files_name_to_its_first_part(self):
        from mediabrowser.core import chapter_edit, marking

        chapters = [{"index": 0, "start": 0.0, "end": 600.0, "title": "Whole Show",
                     "source": naming.FILENAME_SOURCE}]
        split, _ = chapter_edit.split(chapters, 300.0)
        assert [c["title"] for c in split] == [None, None]
        sheet = marking.MarkSheet(600.0, chapters)
        assert sheet.marks()[0].title is None


class TestMarkedNamed:
    def test_marked_is_named_whatever_its_chapters_say(self):
        partly = dict(video(["Kagenami", "Chapter 02"]), marked_named=True)
        status = naming.status(partly)
        assert status.state == naming.MARKED and not status.needs_work
        assert status.describe() == "Marked named" and status.fraction == 1.0
        assert naming.status(partly, marked=False).state == naming.PARTLY

    def test_a_rescan_keeps_the_mark_and_a_reset_clears_it(self):
        from mediabrowser.core import library, reset

        assert naming.MARKED_KEY in library.CARRIED_OVER_KEYS
        assert naming.MARKED_KEY in reset.VIDEO_KEYS
        marked = dict(video(["A", "B"]), marked_named=True)
        assert "its being marked named" in reset.describe_video(marked)
