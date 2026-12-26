# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""What a scan finds beside a disc, what it can't put on the shelf and says so, and what
a disc of a set is called. Real folders; only ffprobe and libbluray are stood in for."""

import os

import pytest

from mediabrowser.core import (
    bluray,
    config,
    dvd,
    ffprobe_chapters,
    frames,
    library,
    protection,
    scanner,
    store,
    utils,
)
from tests import bdmv_builder as bd


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path / "data")
    monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "data" / "libraries")
    monkeypatch.setattr(config, "LEGACY_LIBRARY_FILE", tmp_path / "data" / "library.json")
    monkeypatch.setattr(config, "ARTWORK_DIR", tmp_path / "data" / "artwork")


@pytest.fixture
def root(tmp_path, monkeypatch):
    """A library whose files all read as one 300-second video, and whose discs as one
    title of 600 seconds."""
    chapters = [{"title": None, "start": 0.0, "end": 150.0},
                {"title": None, "start": 150.0, "end": 300.0}]
    monkeypatch.setattr(ffprobe_chapters, "read_regular_file_info", lambda path, **kw: {
        "duration": 300.0, "chapters": [dict(c) for c in chapters]})
    monkeypatch.setattr(bluray, "probe_bluray_disc", lambda path, minimum: [
        {"title_idx": 0, "playlist": 1, "duration": 600.0,
         "chapters": [{"title": None, "start": 0.0, "end": 600.0}]}])
    monkeypatch.setattr(bluray, "is_available", lambda: True)
    root = tmp_path / "Concerts"
    root.mkdir()
    return root


def video(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 100)
    return path


def disc(folder):
    return bd.make_disc(folder, clips={"00001": b"m2ts"}, clip_info={"00001": False},
                        index=bd.index_bdmv([0], None, None),
                        objects=bd.movie_objects([]), playlists={1: ["00001"]})


def names(data):
    return sorted(v["display_name"] for v in data["videos"].values())


def why(data):
    return {os.path.basename(s["path"]): s["why"] for s in data[library.SKIPPED_KEY]}


class TestADiscBesideOtherVideos:
    def test_a_disc_copied_into_the_librarys_own_folder_keeps_every_name(self, root):
        clip = video(root / "Harbor Lights.mkv")
        video(root / "Festivals" / "Openair.mkv")
        data = library.rescan(root)
        video_id = store.make_video_id("file", clip)
        data["videos"][video_id]["chapters"][0].update(title="Lanterns", source="manual")
        store.save_library(data)

        disc(root)
        data = library.rescan(root)
        assert names(data) == ["Concerts", "Harbor Lights", "Openair"]
        assert data["videos"][video_id]["chapters"][0]["title"] == "Lanterns"

    def test_the_discs_own_pieces_arent_videos(self, root):
        disc(root / "Glass Harbor")
        video(root / "Glass Harbor" / "CERTIFICATE" / "stray.m2ts")
        video(root / "Glass Harbor" / "Interviews" / "Backstage.mkv")
        assert [(kind, path.name) for kind, path in scanner.find_media_units(root)] == [
            ("bluray", "Glass Harbor"), ("file", "Backstage.mkv")]

    def test_nor_are_a_dvds(self, root):
        folder = root / "Glass Harbor"
        video(folder / "VIDEO_TS" / "VIDEO_TS.IFO")
        video(folder / "VIDEO_TS" / "VTS_01_1.VOB")
        video(folder / "Backstage.mkv")
        assert [(kind, path.name) for kind, path in scanner.find_media_units(root)] == [
            ("dvd", "Glass Harbor"), ("file", "Backstage.mkv")]
        # The VIDEO_TS folder itself as the library's: nothing in it is a video.
        assert [kind for kind, _ in scanner.find_media_units(folder / "VIDEO_TS")] == ["dvd"]


class TestWhatIsSkippedIsSaid:
    def test_a_disc_image(self, root):
        video(root / "Glass Harbor.ISO")
        data = library.rescan(root)
        assert data["videos"] == {} and "disc image" in why(data)["Glass Harbor.ISO"]

    def test_a_disc_folder_not_in_capitals(self, root):
        disc(root / "Glass Harbor")
        (root / "Glass Harbor" / "BDMV").rename(root / "Glass Harbor" / "bdmv")
        assert "rename it to BDMV" in why(library.rescan(root))["Glass Harbor"]

    def test_a_disc_still_being_copied_until_it_is_there(self, root):
        folder = disc(root / "Glass Harbor")
        index = (folder / "BDMV" / "index.bdmv").read_bytes()
        (folder / "BDMV" / "index.bdmv").unlink()
        said = why(library.rescan(root))["Glass Harbor"]
        assert "no index.bdmv" in said and "PLAYLIST" not in said
        (folder / "BDMV" / "index.bdmv").write_bytes(index)
        data = library.rescan(root)
        assert names(data) == ["Glass Harbor"] and data[library.SKIPPED_KEY] == []

    def test_a_link_to_a_folder(self, root, tmp_path):
        disc(tmp_path / "Elsewhere")
        (root / "Glass Harbor").symlink_to(tmp_path / "Elsewhere")
        assert why(library.rescan(root)) == {"Glass Harbor": scanner.LINK}

    def test_a_disc_libbluray_cant_open_or_isnt_there_for(self, root, monkeypatch):
        disc(root / "Glass Harbor")

        def fails(path, minimum):
            raise bluray.BlurayError("bd_open failed")

        monkeypatch.setattr(bluray, "probe_bluray_disc", fails)
        assert why(library.rescan(root)) == {"Glass Harbor": library.BLURAY_UNREAD}
        monkeypatch.setattr(bluray, "is_available", lambda: False)
        assert why(library.rescan(root)) == {"Glass Harbor": library.NO_LIBBLURAY}

    def test_a_file_that_isnt_a_video_yet(self, root, monkeypatch):
        video(root / "Copying.mkv")

        def fails(path, **kw):
            raise RuntimeError("moov atom not found")

        monkeypatch.setattr(ffprobe_chapters, "read_regular_file_info", fails)
        assert "still being copied" in why(library.rescan(root))["Copying.mkv"]

    def test_a_video_known_already_that_cant_be_read_now(self, root, monkeypatch):
        clip = video(root / "Openair.mkv")
        before = library.rescan(root)["videos"]
        clip.write_bytes(b"y" * 50)

        def fails(path, **kw):
            raise RuntimeError("moov atom not found")

        monkeypatch.setattr(ffprobe_chapters, "read_regular_file_info", fails)
        data = library.rescan(root)
        assert data["videos"] == before
        assert "what was known of it is kept" in why(data)["Openair.mkv"]

    def test_a_dvd_still_being_copied(self, root):
        video(root / "Glass Harbor" / "VIDEO_TS" / "VTS_01_1.VOB")
        assert "no VIDEO_TS.IFO" in why(library.rescan(root))["Glass Harbor"]

    def test_it_isnt_stored_with_the_library(self, root):
        video(root / "Glass Harbor.iso")
        library.rescan(root)
        assert library.SKIPPED_KEY not in store.load_library_for_root(str(root))


class TestWhatCouldntBeReadIsKept:
    def test_a_disc_that_reads_as_empty_this_time(self, root, monkeypatch):
        disc(root / "Glass Harbor")
        before = library.rescan(root)["videos"]
        monkeypatch.setattr(bluray, "probe_bluray_disc", lambda path, minimum: [])
        data = library.rescan(root)
        assert data["videos"] == before
        assert "what was known of it is kept" in why(data)["Glass Harbor"]

    def test_videos_in_a_folder_that_cant_be_listed(self, root, monkeypatch):
        folder = root / "Festivals"
        clip = video(folder / "Openair.mkv")
        library.rescan(root)
        real = os.scandir

        def scandir(path):
            if os.fspath(path) == str(folder):
                raise PermissionError(13, "Permission denied", str(folder))
            return real(path)

        monkeypatch.setattr(os, "scandir", scandir)
        data = library.rescan(root)
        assert list(data["videos"]) == [store.make_video_id("file", clip)]
        assert "Permission denied" in why(data)["Festivals"]


def dvd_disc(folder):
    video(folder / "VIDEO_TS" / "VIDEO_TS.IFO")
    video(folder / "VIDEO_TS" / "VTS_01_0.IFO")
    video(folder / "VIDEO_TS" / "VTS_01_1.VOB")
    return folder


@pytest.fixture
def dvds(monkeypatch):
    """A DVD that reads as one title of 600 seconds, where its IFO can be read."""
    def probe(path, minimum):
        (path / "VIDEO_TS" / "VIDEO_TS.IFO").read_bytes()
        return [{"title_idx": 0, "vts": 1, "duration": 600.0,
                 "chapters": [{"title": None, "start": 0.0, "end": 600.0}]}]

    monkeypatch.setattr(dvd, "probe_dvd_disc", probe)


class TestADiscThatIsntWhole:
    """A disc known already, some of whose files aren't there this time - a share only
    partly back, a copy begun again - costs nothing that was known of it."""

    @pytest.fixture(params=["bluray", "dvd"])
    def known(self, request, root, dvds):
        """(its folder, its index, its entry) for a disc given a name, a chapter's title
        and its own Private flag."""
        if request.param == "bluray":
            folder = disc(root / "Glass Harbor")
            index = folder / "BDMV" / "index.bdmv"
        else:
            folder = dvd_disc(root / "Glass Harbor")
            index = folder / "VIDEO_TS" / "VIDEO_TS.IFO"
        data = library.rescan(root)
        ((video_id, entry),) = data["videos"].items()
        library.set_custom_name(entry, "The Long Night")
        entry["chapters"][0].update(title="Lanterns", source="manual")
        entry[protection.PRIVATE] = True
        store.save_library(data)
        return folder, index, {video_id: entry}

    def test_it_is_kept_as_it_was_and_said(self, root, known):
        _folder, index, before = known
        held = index.read_bytes()
        index.unlink()
        data = library.rescan(root)
        assert data["videos"] == before, "and its pieces aren't videos of their own"
        said = why(data)["Glass Harbor"]
        assert index.name in said and "what was known of it is kept" in said
        index.write_bytes(held)
        data = library.rescan(root)
        ((video_id, entry),) = data["videos"].items()
        assert video_id in before and entry["display_name"] == "The Long Night"
        assert entry["chapters"][0]["title"] == "Lanterns" and entry[protection.PRIVATE]
        assert data[library.SKIPPED_KEY] == []

    def test_all_of_it_gone_from_its_folder_it_is_missing_not_forgotten(self, root, known):
        folder, index, before = known
        video(folder / "notes.txt")
        index.parent.rename(root / "away")
        (root / "away").rename(root.parent / "away")
        data = library.rescan(root)
        assert data["videos"] == before
        assert library.missing_videos(data) == list(before), "so it can be removed"
        seen = library.presence([(str(root), {
            key: library.looked_for(entry) for key, entry in before.items()})])
        assert seen.missing == set(before)
        ((group),) = library.missing_by_folder(data, list(before), seen)
        assert group["folder"] == str(root) and group["exists"]

        (root.parent / "away").rename(index.parent)
        data = library.rescan(root)
        assert library.missing_videos(data) == []
        seen = library.presence([(str(root), {
            key: library.looked_for(entry) for key, entry in before.items()})])
        assert seen.missing == frozenset()

    def test_its_folder_gone_as_well_that_is_said(self, root, dvds):
        disc(root / "Shows" / "Glass Harbor")
        video(root / "Openair.mkv")
        data = library.rescan(root)
        (root / "Shows").rename(root.parent / "away")
        seen = library.presence([(str(root), {
            key: library.looked_for(entry) for key, entry in data["videos"].items()})])
        ((group),) = library.missing_by_folder(data, list(seen.missing), seen)
        assert group["folder"] == str(root / "Shows") and not group["exists"]

    def test_moved_into_a_folder_of_its_own_its_names_go_with_it(self, root, known):
        folder, index, before = known
        (folder / "Disc 1").mkdir()
        index.parent.rename(folder / "Disc 1" / index.parent.name)
        ((entry),) = library.rescan(root)["videos"].values()
        assert entry["path"] == str(folder / "Disc 1")
        assert entry["display_name"] == "The Long Night"
        assert entry["chapters"][0]["title"] == "Lanterns" and entry[protection.PRIVATE]

    @pytest.mark.parametrize("trouble", ["gone", "empty"])
    def test_one_titles_file_gone_no_other_takes_its_names(self, root, monkeypatch, trouble):
        """libbluray counts the titles it finds: without the second's playlist the third
        is second, and took its name and its Private flag - and had lost its own when the
        file was back."""
        folder = disc(root / "Glass Harbor")
        playlists = folder / "BDMV" / "PLAYLIST"
        for n in (1, 2, 3):
            (playlists / f"0000{n}.mpls").write_bytes(b"MPLS")

        def probe(path, minimum):
            there = [n for n in (1, 2, 3) if (playlists / f"0000{n}.mpls").exists()
                     and (playlists / f"0000{n}.mpls").stat().st_size]
            return [{"title_idx": i, "playlist": n, "duration": 600.0 * n,
                     "chapters": [{"title": None, "start": 0.0, "end": 600.0 * n}]}
                    for i, n in enumerate(there)]

        monkeypatch.setattr(bluray, "probe_bluray_disc", probe)
        data = library.rescan(root)
        for entry in data["videos"].values():
            library.set_custom_name(entry, f"Night {entry['playlist']}")
            entry[protection.PRIVATE] = entry["playlist"] == 2
        store.save_library(data)
        before = data["videos"]

        lost = playlists / "00002.mpls"
        if trouble == "gone":
            lost.unlink()
        else:
            lost.write_bytes(b"")
        data = library.rescan(root)
        assert data["videos"] == before and "00002.mpls" in why(data)["Glass Harbor"]
        afresh = library.rescan(root, fresh=True)["videos"].values()
        assert sorted(v["playlist"] for v in afresh) == [1, 3]

    def test_nor_a_dvds(self, root, dvds, monkeypatch):
        folder = dvd_disc(root / "Glass Harbor")
        before = library.rescan(root)["videos"]
        (folder / "VIDEO_TS" / "VTS_01_0.IFO").unlink()
        monkeypatch.setattr(dvd, "probe_dvd_disc", lambda path, minimum: [
            {"title_idx": 3, "vts": 2, "duration": 700.0,
             "chapters": [{"title": None, "start": 0.0, "end": 700.0}]}])
        data = library.rescan(root)
        assert data["videos"] == before
        assert "VTS_01_0.IFO" in why(data)["Glass Harbor"]

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads everything")
    @pytest.mark.parametrize("mode", [0o000, 0o400], ids=["closed", "listed only"])
    def test_a_disc_this_isnt_let_read_ends_nobody_elses_scan(self, root, known, mode):
        _folder, index, before = known
        video(root / "Openair.mkv")
        disc(root / "Another" / "Disc 1")
        index.parent.chmod(mode)
        (root / "Another" / "Disc 1" / "BDMV").chmod(mode)
        try:
            data = library.rescan(root)
        finally:
            index.parent.chmod(0o755)
            (root / "Another" / "Disc 1" / "BDMV").chmod(0o755)
        assert before.items() <= data["videos"].items() and len(data["videos"]) == 2
        said = why(data)
        assert "couldn't be read" in said["Glass Harbor"]
        assert "couldn't be read" in said["Disc 1"]

    def test_put_behind_a_link_it_is_kept(self, root, known, tmp_path):
        folder, _index, before = known
        folder.rename(tmp_path / "Elsewhere")
        folder.symlink_to(tmp_path / "Elsewhere")
        assert library.rescan(root)["videos"] == before

    def test_a_title_no_longer_on_a_disc_that_was_read_goes(self, root, known, monkeypatch):
        folder, _index, before = known
        other = [{"title_idx": 5, "playlist": 6, "vts": 1, "duration": 900.0,
                  "chapters": [{"title": None, "start": 0.0, "end": 900.0}]}]
        monkeypatch.setattr(bluray, "probe_bluray_disc", lambda path, minimum: other)
        monkeypatch.setattr(dvd, "probe_dvd_disc", lambda path, minimum: other)
        ((entry),) = library.rescan(root)["videos"].values()
        assert entry["title_idx"] == 5


class TestABlurayAndADvdInOneFolder:
    def test_both_are_on_the_shelf(self, root, dvds):
        dvd_disc(disc(root / "Glass Harbor"))
        data = library.rescan(root)
        assert sorted(v["type"] for v in data["videos"].values()) == ["bluray", "dvd"]
        assert data[library.SKIPPED_KEY] == []

    def test_each_keeps_its_own_names_when_they_move(self, root, dvds):
        folder = dvd_disc(disc(root / "Glass Harbor"))
        data = library.rescan(root)
        for entry in data["videos"].values():
            library.set_custom_name(entry, f"The {entry['type']}")
        store.save_library(data)
        folder.rename(root / "Copper Coast")
        videos = library.rescan(root)["videos"].values()
        assert {v["type"]: v["display_name"] for v in videos} == {
            "bluray": "The bluray", "dvd": "The dvd"}
        assert all(v["path"].endswith("Copper Coast") for v in videos)

    def test_nor_are_their_frames_taken_for_each_others(self):
        both = [{"type": "bluray", "path": "/m/Glass Harbor", "playlist": 1, "title_idx": 0},
                {"type": "dvd", "path": "/m/Glass Harbor", "title_idx": 1}]
        assert len({frames._key(each, 3.0, 512) for each in both}) == 2

    def test_a_dvd_folder_with_nothing_in_it_isnt_worth_a_word(self, root):
        (disc(root / "Glass Harbor") / "VIDEO_TS").mkdir()
        assert library.rescan(root)[library.SKIPPED_KEY] == []


class TestADiscOfASet:
    def test_its_folder_is_said_after_the_shows(self, root):
        show = root / "GLASS HARBOR" / "GLASS HARBOR - LIVE - NIGHT ONE [2026]"
        disc(show / "Disc 1")
        disc(show / "Disc 2")
        data = library.rescan(root)
        assert names(data) == ["GLASS HARBOR - LIVE - NIGHT ONE [2026] - Disc 1",
                               "GLASS HARBOR - LIVE - NIGHT ONE [2026] - Disc 2"]
        assert all(utils.matches_search(v, v["chapters"], "glass harbor")
                   for v in data["videos"].values())

    def test_one_already_on_the_shelf_as_disc_1_is_named_by_the_next_rescan(self, root):
        disc(root / "Glass Harbor" / "Disc 1")
        disc(root / "Glass Harbor" / "Disc 2")
        data = library.rescan(root)
        first, second = (store.make_video_id("bluray", root / "Glass Harbor" / name, 0)
                         for name in ("Disc 1", "Disc 2"))
        for video_id, name in ((first, "Disc 1"), (second, "Disc 2")):
            data["videos"][video_id].update(display_name=name, auto_name=name)
        library.set_custom_name(data["videos"][second], "The Encore")
        store.save_library(data)

        videos = library.rescan(root)["videos"]
        assert videos[first]["display_name"] == "Glass Harbor - Disc 1"
        assert videos[second]["display_name"] == "The Encore", "a name given by hand stays"
        assert videos[second]["auto_name"] == "Glass Harbor - Disc 2"

    @pytest.mark.parametrize("path, name", [
        ("/m/Glass Harbor/CD2", "Glass Harbor - CD2"),
        ("/m/Glass Harbor/Blu-ray/Disc 1", "Glass Harbor - Blu-ray - Disc 1"),
        ("/m/Glass Harbor/DVD1/VIDEO_TS", "Glass Harbor - DVD1"),
        ("/m/Glass Harbor/Bonus Disc", "Glass Harbor - Bonus Disc"),
        ("/m/Glass Harbor/VIDEO_TS", "Glass Harbor"),
        ("/m/Shows/Glass Harbor", "Glass Harbor"),
        ("/m/Shows/13 Moons", "13 Moons"),
        ("/m/Shows/Discovery", "Discovery"),
        ("/Disc 1", "Disc 1"),
    ])
    def test_only_a_folder_that_says_nothing_else(self, path, name):
        assert library.disc_name_of(path) == name

    @pytest.mark.parametrize("path, name", [
        ("/m/Shows/Ray", "Ray"), ("/m/Shows/21", "21"),
        ("/m/Glass Harbor/Blu Ray", "Glass Harbor - Blu Ray"), ("/m/Glass Harbor/2",
                                                                "Glass Harbor - 2"),
        ("/m/Glass Harbor/02", "Glass Harbor - 02"),
    ])
    def test_a_title_that_is_short_or_a_number_is_still_a_title(self, path, name):
        assert library.disc_name_of(path) == name

    def test_a_search_for_its_release_leaves_the_disc_number_out(self):
        found = {"display_name": "Glass Harbor - Live in Copperfield - Disc 1 - Title 3",
                 "type": "bluray", "path": "/m/Glass Harbor - Live in Copperfield/Disc 1"}
        assert utils.suggest_search_query(found, "/m") == "Glass Harbor Live in Copperfield"

    @pytest.mark.parametrize("kind, path, name", [
        ("file", "/m/Glass Harbor - Ray.mkv", "Glass Harbor - Ray"),
        ("file", "/m/Glass Harbor - Disc 1.mkv", "Glass Harbor - Disc 1"),
        ("bluray", "/m/Glass Harbor - Extra", "Glass Harbor - Extra"),
        ("dvd", "/m/Glass Harbor - Volume 2", "Glass Harbor - Volume 2"),
    ])
    def test_but_nothing_a_scan_didnt_put_there(self, kind, path, name):
        found = {"display_name": name, "type": kind, "path": path}
        assert utils.suggest_search_query(found, "/m") == name.replace(" - ", " ")

    def test_nor_is_the_show_taken_for_its_artist(self):
        found = {"display_name": "Live in Copperfield - Disc 1", "type": "bluray",
                 "path": "/m/Glass Harbor/Live in Copperfield/Disc 1"}
        assert utils.guess_artist(found, "/m") == "Glass Harbor"
