# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Store tests. Every one redirects the data directory at a tmp_path, so a
test run never reads or writes the real ~/.local/share library.
"""

import json
import os
from pathlib import Path

import pytest

from mediabrowser.core import config, library, store


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "libraries")
    monkeypatch.setattr(config, "LEGACY_LIBRARY_FILE", tmp_path / "library.json")
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", tmp_path / "settings.json")
    return tmp_path


class TestVideoId:
    def test_it_is_stable_for_the_same_input(self):
        assert store.make_video_id("file", "/media/a.mkv") == store.make_video_id(
            "file", "/media/a.mkv"
        )

    def test_different_paths_differ(self):
        assert store.make_video_id("file", "/media/a.mkv") != store.make_video_id(
            "file", "/media/b.mkv"
        )

    def test_bluray_titles_of_one_disc_differ(self):
        assert store.make_video_id("bluray", "/media/DISC", 0) != store.make_video_id(
            "bluray", "/media/DISC", 1
        )

    def test_kind_is_part_of_the_identity(self):
        assert store.make_video_id("file", "/media/x") != store.make_video_id("bluray", "/media/x")


class TestLibraryRoundTrip:
    def test_a_saved_library_reads_back_the_same(self, tmp_path):
        root = str(tmp_path / "Videos")
        data = store.default_library(root)
        data["videos"]["abc"] = {
            "type": "file",
            "path": "/media/a.mkv",
            "display_name": "A",
            "duration": 100.0,
            "chapters": [{"title": "One", "start": 0.0, "end": 100.0, "source": "manual"}],
        }
        store.save_library(data)

        assert store.load_library_for_root(root) == data

    def test_an_unscanned_folder_loads_as_an_empty_library(self, tmp_path):
        data = store.load_library_for_root(str(tmp_path / "never-scanned"))
        assert data["videos"] == {}

    def test_each_folder_gets_its_own_file(self, tmp_path):
        for name in ("one", "two"):
            data = store.default_library(str(tmp_path / name))
            data["videos"][name] = {"display_name": name}
            store.save_library(data)

        assert set(store.load_library_for_root(str(tmp_path / "one"))["videos"]) == {"one"}
        assert set(store.load_library_for_root(str(tmp_path / "two"))["videos"]) == {"two"}

    def test_a_corrupt_file_loads_as_empty_rather_than_raising(self, tmp_path):
        root = str(tmp_path / "Videos")
        store.save_library(store.default_library(root))
        path = store._file_for_root(root)
        path.write_text("{not json", encoding="utf-8")

        assert store.load_library_for_root(root)["videos"] == {}

    def test_missing_settings_keys_are_filled_in_on_load(self, tmp_path):
        import json

        root = str(tmp_path / "Videos")
        config.ensure_data_dir()
        store._file_for_root(root).write_text(
            json.dumps({"videos": {}}), encoding="utf-8"
        )
        data = store.load_library_for_root(root)
        assert "library_root" in data["settings"]
        assert "min_bluray_title_seconds" in data["settings"]


class TestListAndDelete:
    def test_scanned_folders_are_listed_with_their_counts(self, tmp_path):
        data = store.default_library(str(tmp_path / "Videos"))
        data["videos"] = {"a": {}, "b": {}}
        store.save_library(data)

        listed = store.list_libraries()
        assert len(listed) == 1
        assert listed[0]["video_count"] == 2

    def test_deleting_removes_only_that_folders_data(self, tmp_path):
        for name in ("one", "two"):
            store.save_library(store.default_library(str(tmp_path / name)))

        store.delete_library(str(tmp_path / "one"))

        roots = {lib["root"] for lib in store.list_libraries()}
        assert roots == {str((tmp_path / "two").resolve())}

    def test_deleting_an_unknown_folder_is_harmless(self, tmp_path):
        store.delete_library(str(tmp_path / "never-scanned"))


class TestAppSettings:
    def test_defaults_apply_before_anything_is_saved(self):
        assert store.load_app_settings()["musicbrainz_format"] == "xml"

    def test_saved_settings_read_back(self):
        store.save_app_settings({"musicbrainz_format": "json"})
        assert store.load_app_settings()["musicbrainz_format"] == "json"

    def test_unknown_keys_survive_a_round_trip(self):
        store.save_app_settings({"musicbrainz_format": "json", "future_option": 3})
        assert store.load_app_settings()["future_option"] == 3

    def test_a_partial_file_still_gets_the_defaults(self):
        store.save_app_settings({"future_option": 3})
        assert store.load_app_settings()["musicbrainz_format"] == "xml"


def _cant_read_files() -> bool:
    """Whether a file made unreadable (chmod 000) can't be read here: it can, as root."""
    return hasattr(os, "geteuid") and os.geteuid() != 0


class TestARecordThatCantBeRead:
    """A library's record the app can't read is never written over: a damaged one is
    set aside under a name of its own and the window told where, once; one the disk
    can't give just now is left alone until it can."""

    def named(self, tmp_path):
        root = tmp_path / "Glass Harbor"
        root.mkdir()
        data = store.default_library(str(root))
        data["videos"]["v1"] = {"type": "file", "path": str(root / "gone.mkv"),
                                "display_name": "gone", "custom_name": "Copperfield Hall 2026",
                                "duration": 10.0, "chapters": []}
        store.save_library(data)
        return str(root.resolve()), store._file_for_root(str(root.resolve()))

    def test_a_damaged_one_is_set_aside_before_a_rescan_starts_it_afresh(self, tmp_path):
        root, path = self.named(tmp_path)
        damaged = path.read_bytes()[:-30]
        path.write_bytes(damaged)

        assert root not in [lib["root"] for lib in store.list_libraries()]
        library.rescan(root)

        aside = path.with_name(path.name + ".unreadable")
        assert aside.read_bytes() == damaged
        assert store.load_library_for_root(root)["videos"] == {}, "started afresh"
        said = " ".join(store.take_notices())
        assert root in said and str(aside) in said
        assert store.take_notices() == [], "said once"

    def test_one_set_aside_before_is_never_written_over(self, tmp_path):
        root, path = self.named(tmp_path)
        path.write_bytes(b"{first")
        store.list_libraries()
        library.rescan(root)
        path.write_bytes(b"{second")
        store.list_libraries()
        assert path.with_name(path.name + ".unreadable").read_bytes() == b"{first"
        assert path.with_name(path.name + ".unreadable-2").read_bytes() == b"{second"

    def test_a_backup_of_it_is_offered(self, tmp_path):
        root, path = self.named(tmp_path)
        store._backup({"path": path}, "moved")
        path.write_bytes(b"[]")
        store.list_libraries()
        said = " ".join(store.take_notices())
        assert "Restore Library" in said and root in said

    @pytest.mark.skipif(not _cant_read_files(), reason="root reads any file")
    def test_one_the_disk_cant_give_is_left_as_it_is(self, tmp_path):
        root, path = self.named(tmp_path)
        before = path.read_bytes()
        store._cache.clear()        # as the app is started again
        path.chmod(0)
        try:
            with pytest.raises(OSError):
                library.rescan(root)
            with pytest.raises(OSError):
                store.save_library(store.load_library_for_root(root))
        finally:
            path.chmod(0o600)
        assert path.read_bytes() == before
        assert store.load_library_for_root(root)["videos"]["v1"]["custom_name"] == (
            "Copperfield Hall 2026")
        assert any(str(path) in notice for notice in store.take_notices())


class TestSettingsThatCantBeRead:
    def test_damaged_settings_are_set_aside_and_never_written_over(self):
        config.APP_SETTINGS_FILE.write_text('{"allow_ai": true, "ai_model": ', encoding="utf-8")
        settings = store.load_app_settings()
        assert settings == store.DEFAULT_APP_SETTINGS
        store.save_app_settings(dict(settings, musicbrainz_format="json"))

        aside = config.APP_SETTINGS_FILE.with_name("settings.json.unreadable")
        assert aside.read_text(encoding="utf-8") == '{"allow_ai": true, "ai_model": '
        assert store.load_app_settings()["musicbrainz_format"] == "json"
        said = " ".join(store.take_notices())
        assert str(aside) in said and "Privacy" in said

    @pytest.mark.skipif(not _cant_read_files(), reason="root reads any file")
    def test_settings_the_disk_cant_give_are_never_saved_over(self):
        store.save_app_settings({"allow_ai": True, "ai_model": "kept"})
        before = config.APP_SETTINGS_FILE.read_bytes()
        config.APP_SETTINGS_FILE.chmod(0)
        try:
            settings = store.load_app_settings()
            assert not settings.get("allow_ai"), "nothing allowed that can't be read"
            settings["musicbrainz_format"] = "json"
            store.save_app_settings(settings)
        finally:
            config.APP_SETTINGS_FILE.chmod(0o600)
        assert config.APP_SETTINGS_FILE.read_bytes() == before
        assert store.load_app_settings()["ai_model"] == "kept"
        assert any("settings" in notice for notice in store.take_notices())


class TestTheOlderLibraryFile:
    """library.json, from before each library had a file of its own, is moved into the
    new layout at start - and never deleted unread."""

    def video(self, root, name, titles):
        return {"type": "file", "path": str(Path(root) / f"{name}.mkv"), "display_name": name,
                "duration": 200.0,
                "chapters": [{"title": title, "start": i * 100.0, "end": (i + 1) * 100.0,
                              "source": "manual" if title else "auto-numbered"}
                             for i, title in enumerate(titles)]}

    def legacy(self, data):
        config.LEGACY_LIBRARY_FILE.write_text(json.dumps(data), encoding="utf-8")

    def test_one_alone_becomes_its_librarys_record(self, tmp_path):
        root = str(tmp_path / "Glass Harbor")
        data = store.default_library(root)
        data["videos"]["a"] = self.video(root, "Northbound", ["Paper Lanterns", "Song 7"])
        self.legacy(data)
        store.migrate_legacy_library()
        assert not config.LEGACY_LIBRARY_FILE.exists()
        assert store.load_library_for_root(root)["videos"]["a"]["chapters"][0]["title"] == (
            "Paper Lanterns")

    def test_one_beside_its_librarys_record_is_restored_into_it_and_kept(self, tmp_path):
        root = str((tmp_path / "Glass Harbor").resolve())
        now = store.default_library(root)
        now["videos"]["both"] = self.video(root, "Copperfield Hall 2026", ["", ""])
        store.save_library(now)
        older = store.default_library(root)
        older["videos"]["both"] = self.video(root, "Copperfield Hall 2026",
                                             ["Paper Lanterns", ""])
        older["videos"]["only"] = self.video(root, "Copperfield Hall 2024",
                                             ["Northbound", "Song 7"])
        self.legacy(older)

        store.migrate_legacy_library()

        videos = store.load_library_for_root(root)["videos"]
        assert videos["both"]["chapters"][0]["title"] == "Paper Lanterns"
        assert videos["only"]["chapters"][1]["title"] == "Song 7"
        assert not config.LEGACY_LIBRARY_FILE.exists()
        reasons = sorted(backup["reason"] for backup in store.list_backups())
        assert reasons == sorted([store.BACKUP_REASONS["upgraded"],
                                  store.BACKUP_REASONS["restored"]])
        upgraded = next(b for b in store.list_backups()
                        if b["reason"] == store.BACKUP_REASONS["upgraded"])
        assert set(upgraded["videos"]) == {"both", "only"}
        assert "Restore Library" in " ".join(store.take_notices())

    def test_a_damaged_one_is_set_aside_not_deleted(self):
        config.LEGACY_LIBRARY_FILE.write_text('{"settings": {"library_root": "/m', "utf-8")
        store.migrate_legacy_library()
        aside = config.LEGACY_LIBRARY_FILE.with_name("library.json.unreadable")
        assert aside.read_text(encoding="utf-8") == '{"settings": {"library_root": "/m'
        assert str(aside) in " ".join(store.take_notices())

    def test_one_with_videos_and_no_folder_is_set_aside(self):
        self.legacy({"settings": {"library_root": None}, "videos": {"a": {"path": "/m/a"}}})
        store.migrate_legacy_library()
        assert config.LEGACY_LIBRARY_FILE.with_name("library.json.unreadable").exists()

    def test_an_empty_one_from_before_any_scan_goes(self):
        self.legacy(store.default_library())
        store.migrate_legacy_library()
        assert not config.LEGACY_LIBRARY_FILE.exists()
        assert list(config.DATA_DIR.glob("library.json*")) == []

    @pytest.mark.skipif(not _cant_read_files(), reason="root reads any file")
    def test_one_the_disk_cant_give_is_left_for_the_next_start(self, tmp_path):
        root = str(tmp_path / "Glass Harbor")
        data = store.default_library(root)
        data["videos"]["a"] = self.video(root, "Northbound", ["Paper Lanterns"])
        self.legacy(data)
        before = config.LEGACY_LIBRARY_FILE.read_bytes()
        config.LEGACY_LIBRARY_FILE.chmod(0)
        try:
            store.migrate_legacy_library()
        finally:
            config.LEGACY_LIBRARY_FILE.chmod(0o600)
        assert config.LEGACY_LIBRARY_FILE.read_bytes() == before
        store.migrate_legacy_library()
        assert not config.LEGACY_LIBRARY_FILE.exists()
        assert "a" in store.load_library_for_root(root)["videos"]


class TestMergeChapters:
    """library._merge_chapters decides what survives a rescan."""

    def test_manual_titles_are_carried_forward(self):
        new = [{"title": None, "start": 0, "end": 10}]
        old = [{"title": "Kept", "source": "manual"}]
        assert library._merge_chapters(new, old)[0]["title"] == "Kept"

    def test_musicbrainz_titles_are_carried_forward(self):
        new = [{"title": None, "start": 0, "end": 10}]
        old = [{"title": "Kept", "source": "musicbrainz"}]
        assert library._merge_chapters(new, old)[0]["title"] == "Kept"

    def test_embedded_titles_are_re_read_rather_than_carried(self):
        # The file is the authority for its own embedded names.
        new = [{"title": "Fresh", "start": 0, "end": 10}]
        old = [{"title": "Stale", "source": "embedded"}]
        assert library._merge_chapters(new, old)[0]["title"] == "Fresh"

    def test_a_changed_chapter_count_drops_the_old_titles(self):
        # Index-based matching would put names on the wrong chapters.
        new = [{"title": None, "start": 0, "end": 10}, {"title": None, "start": 10, "end": 20}]
        old = [{"title": "Kept", "source": "manual"}]
        assert library._merge_chapters(new, old)[0]["title"] is None

    def test_untitled_chapters_come_back_auto_numbered(self):
        merged = library._merge_chapters([{"title": None, "start": 0, "end": 10}], None)
        assert merged[0]["source"] == "auto-numbered"
        assert merged[0]["index"] == 0

    def test_an_embedded_title_is_recorded_as_embedded(self):
        merged = library._merge_chapters([{"title": "Has One", "start": 0, "end": 10}], None)
        assert merged[0]["source"] == "embedded"


def test_an_older_file_that_cant_be_restored_is_kept_and_the_start_goes_on(tmp_path,
                                                                           monkeypatch):
    root = str((tmp_path / "Glass Harbor").resolve())
    store.save_library(store.default_library(root))
    older = store.default_library(root)
    older["videos"]["only"] = {"path": f"{root}/a.mkv", "display_name": "a", "chapters": []}
    config.LEGACY_LIBRARY_FILE.write_text(json.dumps(older), encoding="utf-8")

    def refused(path):
        raise OSError("the disk is full")

    monkeypatch.setattr(store, "restore_backup", refused)
    store.migrate_legacy_library()
    assert [b["reason"] for b in store.list_backups()] == [store.BACKUP_REASONS["upgraded"]]
    assert "Restore Library" in " ".join(store.take_notices())


def test_an_older_file_that_cant_be_backed_up_is_left_and_the_start_goes_on(tmp_path,
                                                                            monkeypatch):
    root = str((tmp_path / "Glass Harbor").resolve())
    store.save_library(store.default_library(root))
    older = store.default_library(root)
    older["videos"]["only"] = {"path": f"{root}/a.mkv", "display_name": "a", "chapters": []}
    config.LEGACY_LIBRARY_FILE.write_text(json.dumps(older), encoding="utf-8")
    before = config.LEGACY_LIBRARY_FILE.read_bytes()
    real = store.atomic.write_bytes

    def full(path, data, *args, **kwargs):
        if store.backup_dir() in Path(path).parents:
            raise OSError(28, "No space left on device")
        return real(path, data, *args, **kwargs)

    monkeypatch.setattr(store.atomic, "write_bytes", full)
    store.migrate_legacy_library()
    assert config.LEGACY_LIBRARY_FILE.read_bytes() == before, "left where it was"
    assert store.list_backups() == []
    assert any("No space left" in notice for notice in store.take_notices())
