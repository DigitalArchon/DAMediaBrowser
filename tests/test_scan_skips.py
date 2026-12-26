# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""What a scan finds beside a disc, what it can't put on the shelf and says so, and what
a disc of a set is called. Real folders; only ffprobe and libbluray are stood in for."""

import os

import pytest

from mediabrowser.core import (
    bluray,
    config,
    ffprobe_chapters,
    library,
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

    def test_a_search_for_its_release_leaves_the_disc_number_out(self):
        found = {"display_name": "Glass Harbor - Live in Copperfield - Disc 1 - Title 3",
                 "path": "/m/Glass Harbor - Live in Copperfield/Disc 1"}
        assert utils.suggest_search_query(found, "/m") == "Glass Harbor Live in Copperfield"
