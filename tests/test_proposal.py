# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later

from mediabrowser.core import proposal


def chapters(*spans):
    """Chapters from (start, end) pairs, all untitled."""
    return [{"title": None, "start": s, "end": e, "source": "auto-numbered"} for s, e in spans]


def tracks(*pairs):
    return [{"title": title, "length": length} for title, length in pairs]


class TestDurationMatching:
    def test_chapters_and_tracks_of_the_same_length_line_up(self):
        result = proposal.build(
            chapters((0, 200), (200, 500), (500, 800)),
            tracks(("One", 200), ("Two", 300), ("Three", 300)),
        )
        assert result.mapping() == [(0, "One"), (1, "Two"), (2, "Three")]
        assert all(row.flag == "" for row in result.rows)

    def test_durations_within_tolerance_still_match(self):
        result = proposal.build(
            chapters((0, 200), (200, 500)),
            tracks(("One", 203), ("Two", 298)),
        )
        assert result.mapping() == [(0, "One"), (1, "Two")]

    def test_a_track_matching_nothing_is_listed_as_unused(self):
        result = proposal.build(chapters((0, 200)), tracks(("One", 200), ("Spare", 999)))
        unused = [row for row in result.rows if row.flag == proposal.FLAG_UNUSED]
        assert [row.proposed for row in unused] == ["Spare"]
        # An unused track names nothing, so it must never reach the mapping.
        assert result.mapping() == [(0, "One")]


class TestPositionMarker:
    def _position_matched(self):
        # The second track's duration matches no chapter, so it cannot be
        # anchored by time; order puts it on the chapter left over, and the
        # aligner flags that as the lower-confidence guess it is.
        return proposal.build(
            chapters((0, 300), (300, 600)),
            tracks(("One", 300), ("Two", 999)),
        )

    def test_the_marker_is_shown_in_the_table(self):
        result = self._position_matched()
        flagged = [row for row in result.rows if row.flag == proposal.FLAG_POSITION]
        assert flagged
        assert all(row.proposed.startswith(proposal.POSITION_MARKER) for row in flagged)

    def test_the_marker_is_never_written_into_a_stored_title(self):
        # It means "matched by position, trust it less", not part of the name.
        result = self._position_matched()
        assert all(
            not title.startswith(proposal.POSITION_MARKER) for _, title in result.mapping()
        )


class TestNoDurations:
    def test_tracks_without_durations_fall_back_to_position(self):
        result = proposal.build(
            chapters((0, 200), (200, 500), (500, 800)),
            tracks(("One", None), ("Two", None), ("Three", None)),
        )
        assert result.mapping() == [(0, "One"), (1, "Two"), (2, "Three")]
        assert "matched by position only" in result.summary

    def test_extra_chapters_are_flagged_rather_than_guessed_at(self):
        result = proposal.build(
            chapters((0, 200), (200, 500), (500, 800)),
            tracks(("One", None), ("Two", None)),
        )
        assert result.mapping() == [(0, "One"), (1, "Two")]
        assert [row.flag for row in result.rows][-1] == proposal.FLAG_NO_MATCH

    def test_extra_tracks_are_listed_as_unused(self):
        result = proposal.build(
            chapters((0, 200)),
            tracks(("One", None), ("Two", None)),
        )
        assert [row.flag for row in result.rows] == ["", proposal.FLAG_UNUSED]


class TestGroupedChapters:
    # The last track anchors on the last chapter by time, leaving two chapters
    # and one track before it - so that track's name covers the pair.
    GROUPED_CHAPTERS = ((0, 200), (200, 500), (500, 1500))
    GROUPED_TRACKS = (("Long One", 777), ("Two", 1000))

    def _grouped(self):
        return proposal.build(
            chapters(*self.GROUPED_CHAPTERS), tracks(*self.GROUPED_TRACKS)
        )

    def test_a_track_spanning_several_chapters_names_only_the_first(self):
        mapped = dict(self._grouped().mapping())
        assert mapped[0] == "Long One"
        assert 1 not in mapped, "the second chapter of a group must keep what it had"

    def test_a_grouped_row_shows_the_chapter_range(self):
        assert self._grouped().rows[0].chapter == "1-2"

    def test_a_grouped_row_shows_the_combined_duration(self):
        assert self._grouped().rows[0].duration == "8:20"  # 200s + 300s


class TestEdgeCases:
    def test_no_tracks_proposes_nothing(self):
        result = proposal.build(chapters((0, 200)), [])
        assert result.mapping() == []

    def test_no_chapters_leaves_every_track_unused(self):
        result = proposal.build([], tracks(("One", 200)))
        assert result.mapping() == []
        assert all(row.flag == proposal.FLAG_UNUSED for row in result.rows)

    def test_the_summary_counts_chapters_and_tracks(self):
        result = proposal.build(chapters((0, 200), (200, 500)), tracks(("One", 200)))
        assert "2 chapter(s), 1 track(s)" in result.summary

    def test_every_row_that_names_a_chapter_carries_a_clean_title(self):
        result = proposal.build(
            chapters((0, 300), (300, 600)),
            tracks(("One", 300), ("Two", 300)),
        )
        for row in result.rows:
            if row.chapter_index is not None:
                assert row.title and proposal.POSITION_MARKER not in row.title


def chapters_of(*durations):
    """Back-to-back untitled chapters with the given durations."""
    spans, start = [], 0.0
    for d in durations:
        spans.append((start, start + d))
        start += d
    return chapters(*spans)


class TestAnchorsAreChosenAsAWhole:
    def test_a_coincidental_match_far_ahead_does_not_swallow_the_disc(self):
        # "Opener" (with its intro folded in) matches no single chapter nearby,
        # but happens to equal the last chapter. Anchoring it there would leave
        # nowhere for everything in between.
        result = proposal.build(
            chapters_of(100, 300, 200, 250, 402),
            tracks(("Opener", 400), ("Two", 200), ("Three", 250), ("Four", 402)),
        )
        mapped = dict(result.mapping())
        assert (mapped[2], mapped[3], mapped[4]) == ("Two", "Three", "Four")

    def test_the_other_night_of_a_two_night_release_is_left_unused(self):
        # A real disc: night 1 of a two-night release, whose MusicBrainz entry
        # lists both nights' audio discs and then both nights' video discs
        # (mostly without durations). Chapter 18 fits night 1's Overdriver and
        # night 2's opener equally well; order says it's Overdriver.
        disc = chapters_of(
            108.2, 297.8, 360.9, 262.7, 199.0, 146.3, 214.6, 251.9, 197.1, 321.0,
            410.8, 97.3, 333.3, 255.3, 245.0, 542.5, 117.7, 407.3, 536.3, 90.5,
        )
        night_1 = [
            ("VELVETINE DEATH", 404.133), ("Kagenami", 361.373),
            ("BA BA BOUNCE", 262.693), ("Rondo Rondo Rondo", 198.786),
            ("Yuukasumi", 361.053), ("NOVA", 251.8), ("TxRxN", 197.133),
            ("Offbeat", 321.106), ("Sepiatone", 413.92), ("Glimmer!!", 431.0),
            ("Pass Me Honey!!", 254.813), ("Tsuki Tsuki ☆ Evening", 244.653),
            ("THE ANCHOR", 659.64), ("Overdriiiiiiveeee!!!!!", 407.96),
            ("Path of Embers", 613.946),
        ]
        night_2 = [
            ("VELVETINE DEATH", 407.866), ("Fracture", 302.36),
            ("LA LA LU!!", 239.826), ("Escalator Boy", 194.28), ("ZUVA!", 377.693),
            ("Unfolding", 260.426), ("Second Spring Day", 289.44), ("Moonrise", 279.8),
            ("MIZUKUMO", 385.306), ("Glimmer!!", 429.68), ("Pass Me Honey!!", 254.093),
            ("Tsuki Tsuki ☆ Evening", 246.266), ("THE ANCHOR", 570.933),
            ("Neo Kiro", 477.506), ("Wildmere", 564.52),
        ]
        video_discs = [(title, None) for title, _ in night_1 + night_2]
        result = proposal.build(disc, tracks(*night_1, *night_2, *video_discs))

        mapped = dict(result.mapping())
        assert mapped[1] == "VELVETINE DEATH"
        assert mapped[2] == "Kagenami"
        assert mapped[3] == "BA BA BOUNCE"
        assert mapped[10] == "Sepiatone"
        assert mapped[12] == "Glimmer!!"
        assert mapped[15] == "THE ANCHOR"
        assert mapped[17] == "Overdriiiiiiveeee!!!!!"
        assert mapped[18] == "Path of Embers"
        # Intro, interlude, encore break and outro stay unnamed.
        assert {0, 11, 16, 19}.isdisjoint(mapped)


def chapters_at(starts, end):
    """Untitled chapters starting at `starts`, the last running to `end`."""
    return chapters(*zip(starts, list(starts[1:]) + [end], strict=True))


# Moonfall III & IV: the box set's two CDs for that show, which together are
# the whole video (5230s against 5222s), and the chapters Detect Chapters
# estimated from the video's audio - boundaries up to half a minute out, and
# some songs split in two or three.
MOONFALL_III_IV = [
    ("By The Light Of", 697.0), ("Fracture", 254.0), ("La La Lu!!", 271.0),
    ("Pass Me Honey!!", 257.0), ("Tsuki Tsuki ☆ Evening", 233.0), ("Offbeat", 320.0),
    ("Kagenami", 416.0), ("Mizukumo", 310.0), ("From Noon Till Night", 285.0),
    ("Overdriiiiiiveeee!!!!!", 368.0), ("Path Of Embers", 469.0), ("The Anchor", 581.0),
    ("Kaze, Mizu, Hoshi", 761.0),
]
ESTIMATED_III_IV = [
    0.0, 697.0, 953.0, 1204.0, 1492.0, 1721.5, 2043.5, 2460.5, 2741.0, 3027.5, 3410.0,
    3491.0, 3690.5, 3851.5, 4076.5, 4166.5, 4460.5, 5134.5,
]


class TestTracksThatAreTheWholeVideo:
    def _named(self, starts, pairs=MOONFALL_III_IV, end=5230.225):
        return proposal.build(chapters_at(starts, end), tracks(*pairs))

    def test_estimated_chapters_are_named_by_where_each_song_plays(self):
        # Named by length, chapter 2 came out as Pass Me Honey!! - Fracture
        # and Pass Me Honey!! are within seconds of each other's length.
        mapped = dict(self._named(ESTIMATED_III_IV).mapping())
        assert mapped[1] == "Fracture"
        assert mapped[4] == "Tsuki Tsuki ☆ Evening"
        assert mapped[8] == "From Noon Till Night"
        songs = [t for t in mapped.values() if not t.startswith("Intro to ")]
        assert sorted(songs) == sorted(t for t, _ in MOONFALL_III_IV)

    def test_a_song_cut_in_pieces_is_named_where_it_starts(self):
        # THE ANCHOR was estimated as three chapters (64:12, 69:26, 70:56 in
        # minutes); its name belongs on the first real piece, not the biggest.
        mapped = dict(self._named(ESTIMATED_III_IV).mapping())
        assert mapped[13] == "The Anchor"

    def test_leftover_pieces_say_which_song_they_belong_to(self):
        rows = self._named(ESTIMATED_III_IV).rows
        piece = next(r for r in rows if r.chapter == "15")
        assert piece.flag == proposal.FLAG_NO_MATCH
        assert piece.note == "part of The Anchor"

    def test_a_missed_boundary_says_where_the_song_should_start(self):
        # Without the boundary before La La Lu!!, Fracture's chapter runs on
        # through it; the song is left over, with where to split.
        starts = [s for s in ESTIMATED_III_IV if s != 953.0]
        result = self._named(starts)
        unused = [r for r in result.rows if r.flag == proposal.FLAG_UNUSED]
        assert [(r.proposed, r.note) for r in unused] == [
            ("La La Lu!!", "should start at 15:51")
        ]
        assert dict(result.mapping())[1] == "Fracture"

    def test_a_chapter_well_off_its_track_is_pointed_out(self):
        rows = self._named(ESTIMATED_III_IV).rows
        honey = next(r for r in rows if r.title == "Pass Me Honey!!")
        assert honey.note == "starts 0:18 early"

    def test_an_intro_chapter_is_named_as_the_songs_intro(self):
        # A disc authored with the intro as its own chapter: the CD track
        # includes the intro, but the song's name belongs on the song.
        result = proposal.build(
            chapters((0, 108), (108, 406), (406, 767)),
            tracks(("VELVETINE DEATH", 404.0), ("Kagenami", 361.0)),
        )
        assert result.mapping() == [
            (0, "Intro to VELVETINE DEATH"), (1, "VELVETINE DEATH"), (2, "Kagenami")
        ]

    def test_an_estimated_intro_is_named_too(self):
        # Path of Embers's flag entrance was estimated as its own chapter
        # (56:50 to 58:11, in minutes), ahead of the song.
        mapped = dict(self._named(ESTIMATED_III_IV).mapping())
        assert mapped[10] == "Intro to Path Of Embers"
        assert mapped[11] == "Path Of Embers"

    def test_a_piece_after_the_song_starts_is_not_an_intro(self):
        mapped = dict(self._named(ESTIMATED_III_IV).mapping())
        assert 14 not in mapped and 15 not in mapped, "THE ANCHOR's later pieces"

    def test_tracks_that_are_not_the_whole_video_are_matched_by_length(self):
        # Half a show against the whole video: the lengths decide, as before.
        result = proposal.build(
            chapters((0, 200), (200, 500), (500, 5000)),
            tracks(("One", 200), ("Two", 300)),
        )
        assert result.mapping() == [(0, "One"), (1, "Two")]
        assert all(row.note == "" for row in result.rows)

    def test_a_song_with_an_intro_is_not_called_late(self):
        rows = self._named(ESTIMATED_III_IV).rows
        ror = next(r for r in rows if r.title == "Path Of Embers")
        assert ror.note == ""
