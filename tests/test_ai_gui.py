# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""The AI in the windows: Ask AI in Detect Chapters, Romanise Titles, and
the settings. The model is a stand-in; nothing leaves the machine."""

import hashlib
import html

import pytest

from mediabrowser.core import (
    ai,
    ai_chapters,
    config,
    creds,
    library,
    methods,
    outbound,
    privacy,
    store,
)
from tests.test_chapters_dialog import (
    _finished,
    detect,
    dialog_for,
    file_video,
    paste,
    pump,
)

PySide6 = pytest.importorskip("PySide6")


@pytest.fixture
def configured(monkeypatch):
    monkeypatch.setenv(ai.API_KEY_ENV, "test-key")


@pytest.fixture
def model(monkeypatch):
    """A stand-in for ai_chapters.run that answers from `reply` and
    records the situation it was given."""
    state = {"situations": [], "reply": None, "error": None}

    def run(situation, settings, progress_cb=None, cancel=None, **kwargs):
        state["situations"].append(situation)
        if state["error"]:
            raise ai.AIError(state["error"])
        if progress_cb:
            progress_cb(100)
        return state["reply"](situation)

    monkeypatch.setattr(ai_chapters, "run", run)
    return state


def names_reply(*titles):
    def build(situation):
        chapters = [dict(ch) for ch in situation.chapters]
        rows = []
        for i, title in enumerate(titles):
            if i < len(chapters):
                chapters[i]["title"] = title
                chapters[i]["source"] = "ai"
                if title == "Kagenami":
                    chapters[i]["original_title"] = "カゲナミ"
                rows.append(ai_chapters.Row(i + 1, chapters[i]["start"], title,
                                            chapters[i].get("original_title"),
                                            "high", "", False))
        return ai_chapters.Result(
            mode=situation.mode, chapters=chapters, rows=rows, show="VELVETINE at Starhall",
            notes="", frames_sent=6, model="anthropic/claude-sonnet-5",
        )
    return build


def wait_for_answer(app, dialog):
    return pump(app, lambda: dialog._ai_job is None and dialog._ai_result is not None)


class TestAskingFromChaptersAndNames:
    def test_without_a_key_it_says_so(self, window, tmp_path, measured, no_searching,
                                      monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        assert not dialog.ask_ai_button.isEnabled()
        assert "Settings → AI" in dialog.ai_hint.text()

    def test_a_discs_chapters_are_named_where_they_are(
        self, app, window, tmp_path, measured, no_searching, configured, model
    ):
        model["reply"] = names_reply("Opening", "Kagenami", "Mizukumo")
        video = file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0))
        dialog = dialog_for(window, video, str(tmp_path / "media"))
        assert dialog.ask_ai_button.isEnabled()
        assert "6 frames" in dialog.ai_hint.text() and "claude-sonnet-5" in dialog.ai_hint.text()
        dialog.ask_ai()
        assert wait_for_answer(app, dialog)
        situation = model["situations"][0]
        assert situation.mode == ai_chapters.NAME
        assert situation.context == "VELVETINE / 10-VELVETINE-STARHALL_THE-ANCHOR-EDITION"
        assert situation.translate and situation.frames_per_chapter == 2
        assert dialog.result() == ("name", [
            (0, "Opening", None, "ai"), (1, "Kagenami", "カゲナミ", "ai"),
            (2, "Mizukumo", None, "ai"),
        ])
        assert dialog.title_source() == "ai"
        assert dialog.status.text().startswith("It thinks this is VELVETINE at Starhall.")
        assert dialog.tree.topLevelItem(1).text(3) == "high · カゲナミ"

    def test_applying_stores_the_original_title_too(
        self, app, window, tmp_path, measured, no_searching, configured, model
    ):
        model["reply"] = names_reply("Opening", "Kagenami", "Mizukumo")
        video = file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0))
        window.data = store.default_library(str(tmp_path / "media"))
        window.data["videos"] = {"v": video}
        window.refresh_library()
        window.open_video("v")
        dialog = dialog_for(window, video)
        dialog.ask_ai()
        assert wait_for_answer(app, dialog)
        window.apply_chapters_result(dialog)
        assert [c["title"] for c in video["chapters"]] == ["Opening", "Kagenami", "Mizukumo"]
        assert video["chapters"][1]["original_title"] == "カゲナミ"
        assert all(c["source"] == "ai" for c in video["chapters"])
        window.search.setText("カゲナミ")
        assert [vid for vid, _ in window._sorted_videos()] == ["v"]

    def test_the_proposal_and_the_audio_go_with_a_placed_estimate(
        self, app, window, tmp_path, measured, no_searching, configured, model
    ):
        levels, starts, _ = measured
        model["reply"] = names_reply("A", "B", "C", "D")
        dialog = detect(dialog_for(window, file_video(tmp_path, levels.duration)))
        assert dialog._method == methods.DETECT
        dialog.ask_ai()
        assert wait_for_answer(app, dialog)
        situation = model["situations"][0]
        assert situation.mode == ai_chapters.PLACE
        assert len(situation.chapters) == 4 and situation.candidates
        kind, (chapters, origin) = dialog.result()
        assert kind == "replace" and origin == library.ORIGIN_ESTIMATED
        assert [c["title"] for c in chapters] == ["A", "B", "C", "D"]

    def test_the_tracklist_goes_too_and_frames_can_be_left_out(
        self, app, window, tmp_path, measured, no_searching, configured, model
    ):
        model["reply"] = names_reply("Kagenami", "Mizukumo", "Moonrise")
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        paste(dialog, "カゲナミ\nMizukumo\nMoonrise")
        dialog.ai_frames_check.setChecked(False)
        dialog.ai_translate_check.setChecked(False)
        assert "frames" not in dialog.ai_hint.text() and "tracklist" in dialog.ai_hint.text()
        dialog.ask_ai()
        assert wait_for_answer(app, dialog)
        situation = model["situations"][0]
        assert [t["title"] for t in situation.tracks] == ["カゲナミ", "Mizukumo", "Moonrise"]
        assert situation.tracks_source == "pasted"
        assert situation.frames_per_chapter == 0 and not situation.translate

    def test_changing_anything_drops_the_answer(
        self, app, window, tmp_path, measured, no_searching, configured, model
    ):
        model["reply"] = names_reply("Opening", "Kagenami", "Mizukumo")
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        dialog.ask_ai()
        assert wait_for_answer(app, dialog)
        paste(dialog, "One\nTwo\nThree")
        assert dialog._ai_result is None and dialog.title_source() == "manual"
        assert dialog.result() == ("name", [(0, "One"), (1, "Two"), (2, "Three")])

    def test_a_failure_is_said_and_the_proposal_stays(
        self, app, window, tmp_path, measured, no_searching, configured, model
    ):
        model["error"] = "the Nano-GPT balance is empty"
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        paste(dialog, "One\nTwo\nThree")
        dialog.ask_ai()
        assert pump(app, lambda: dialog._ai_job is None and "balance" in dialog.ai_hint.text())
        assert dialog.result() == ("name", [(0, "One"), (1, "Two"), (2, "Three")])
        assert dialog.ask_ai_button.isEnabled()

    def test_a_single_chapter_blu_ray_has_nothing_to_go_on(
        self, window, tmp_path, measured, no_searching, configured
    ):
        dialog = dialog_for(window, file_video(tmp_path, 900.0, kind="bluray"))
        assert not dialog.ask_ai_button.isEnabled()
        assert "needs something to look at" in dialog.ai_hint.text()


class TestTranslating:
    def test_titles_are_shown_and_applied_with_originals(
        self, app, window, tmp_path, configured, monkeypatch
    ):
        from mediabrowser.gui.dialogs.translate_dialog import TranslateDialog

        video = file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0))
        video["chapters"][0]["title"] = "カゲナミ"
        video["chapters"][2]["title"] = "Mizukumo"
        window.data = store.default_library(str(tmp_path / "media"))
        window.data["videos"] = {"v": video}
        window.refresh_library()
        window.open_video("v")
        monkeypatch.setattr(
            ai_chapters, "translate_titles",
            lambda titles, settings: [("Kagenami", "カゲナミ"), ("Mizukumo", None)],
        )
        dialog = TranslateDialog(window, video)
        # Nothing goes until Romanise: first it says what would, and where.
        assert "Romanise sends these 2 titles to claude-sonnet-5 through Nano-GPT" in (
            dialog.status.text())
        assert outbound.entries() == [] and not dialog._jobs
        dialog.romanise_button.click()
        assert pump(app, lambda: dialog.apply_button.isEnabled())
        assert dialog.tree.topLevelItem(0).text(2) == "Kagenami"
        assert dialog.mapping() == [(0, "Kagenami", "カゲナミ")]
        window.apply_track_mapping(dialog.mapping(), "ai")
        assert video["chapters"][0] == {
            "index": 0, "title": "Kagenami", "start": 0.0, "end": 300.0,
            "source": "ai", "original_title": "カゲナミ",
        }
        assert video["chapters"][2]["source"] == "auto-numbered", "untouched"

    def test_without_a_key_it_points_at_the_settings(self, window, tmp_path, monkeypatch):
        from mediabrowser.gui.dialogs.translate_dialog import TranslateDialog

        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        video = file_video(tmp_path, 900.0, starts=(0.0, 300.0))
        video["chapters"][0]["title"] = "x"
        dialog = TranslateDialog(window, video)
        assert "Settings → AI" in dialog.status.text()
        assert not dialog.apply_button.isEnabled()
        assert not dialog.romanise_button.isEnabled()


class TestSettings:
    def test_saving_keeps_the_key_and_model(self, window, monkeypatch):
        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        dialog = SettingsDialog(window)
        dialog.key.setText(" sk-abc ")
        dialog.model.setCurrentText("anthropic/claude-opus-5.5")
        dialog.frames.setValue(3)
        dialog.search.setCurrentIndex(list(ai.SEARCH_PROVIDERS).index("perplexity"))
        dialog.accept()
        settings = ai.load_settings()
        assert settings[ai.SETTING_KEY] == "sk-abc"
        assert settings[ai.SETTING_MODEL] == "anthropic/claude-opus-5.5"
        assert settings[ai.SETTING_FRAMES] == 3
        assert settings[ai.SETTING_SEARCH] == "perplexity"
        assert settings[ai.SETTING_BASE_URL] == ai.DEFAULT_BASE_URL

    def test_the_key_goes_to_the_keyring_not_the_file(self, window, memory_keyring,
                                                     monkeypatch):
        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        store.save_app_settings({ai.SETTING_KEY: "sk-from-before"})
        dialog = SettingsDialog(window)
        assert dialog.key.text() == "", "a key in the file isn't shown, or used"
        dialog.key.setText("sk-abc")
        dialog.accept()
        assert memory_keyring.store == {
            ("da-media-browser", ai.KEYRING_NAME): "sk-abc",
            ("da-media-browser", ai.KEYRING_ORIGIN_NAME): "https://nano-gpt.com:443"}
        assert "sk-" not in config.APP_SETTINGS_FILE.read_text(encoding="utf-8")

        dialog = SettingsDialog(window)
        assert dialog.key.text() == "sk-abc"
        dialog.key.setText("")
        dialog.accept()
        assert memory_keyring.store == {}

    def test_an_endpoint_with_a_password_in_its_address_is_not_saved(self, window,
                                                                     monkeypatch):
        """This app sends no user name or password written into an address, and keeps
        none in settings.json: Settings says why, and where the key goes instead,
        without repeating either."""
        from mediabrowser.gui.dialogs.settings_dialog import TAB_AI, SettingsDialog

        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        dialog = SettingsDialog(window)
        dialog.tabs.setCurrentIndex(0)
        dialog.base_url.setText("http://alice:Sekrit-77@192.168.1.5:8080/v1")
        dialog.model.setCurrentText("anthropic/claude-opus-5.5")
        dialog.accept()
        assert dialog.result() != dialog.DialogCode.Accepted
        assert dialog.tabs.currentIndex() == TAB_AI
        said = dialog.status.text()
        assert said.startswith("Not saved:") and "user name or password" in said
        assert "API key goes in its own field" in said
        assert "Sekrit-77" not in said and "alice" not in said
        assert ai.load_settings()[ai.SETTING_MODEL] == ai.DEFAULT_MODEL, "nothing saved"
        assert not config.APP_SETTINGS_FILE.exists() or \
            "Sekrit-77" not in config.APP_SETTINGS_FILE.read_text(encoding="utf-8")
        dialog.base_url.setText("http://192.168.1.5:8080/v1")
        dialog.accept()
        assert ai.load_settings()[ai.SETTING_BASE_URL] == "http://192.168.1.5:8080/v1"

    @pytest.fixture
    def asked(self, monkeypatch):
        """QMessageBox.question, answered `answer` ("No" unless set), every question kept."""
        from PySide6.QtWidgets import QMessageBox

        state = {"answer": QMessageBox.No, "questions": []}

        def question(parent, title, text, buttons, default):
            state["questions"].append({"title": title, "text": text, "buttons": buttons,
                                       "default": default})
            return state["answer"]

        monkeypatch.setattr(QMessageBox, "question", question)
        from mediabrowser.gui import plain
        monkeypatch.setattr(plain, "question", question)      # the key's questions
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        return state

    def test_a_saved_key_goes_to_another_server_only_when_asked_and_told_yes(
            self, window, memory_keyring, asked):
        """Asked once where the address is changed, No the default; with No the key stays
        the server's it was entered for, and says why where it would have gone."""
        from PySide6.QtWidgets import QMessageBox

        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        ai.store_key("sk-abc", ai.DEFAULT_BASE_URL)
        dialog = SettingsDialog(window)
        dialog.base_url.setText("https://models.example/v1")
        dialog.privacy_checks[privacy.AI].setChecked(True)
        dialog.test()
        (question,) = asked["questions"]
        assert question["title"] == "Use the saved key?"
        assert question["text"].startswith("Use the saved key with https://models.example?")
        assert "entered for https://nano-gpt.com" in question["text"]
        assert question["default"] == QMessageBox.No
        assert dialog.status.text().startswith("The saved Nano-GPT API key was entered for "
                                               "https://nano-gpt.com, not "
                                               "https://models.example")
        dialog.accept()
        assert len(asked["questions"]) == 1, "asked once"
        settings = ai.load_settings()
        assert settings[ai.SETTING_BASE_URL] == "https://models.example/v1", "saved"
        assert settings[ai.SETTING_KEY] == "" and "isn't sent there" in ai.not_ready(settings)
        assert memory_keyring.store[("da-media-browser", ai.KEYRING_NAME)] == "sk-abc"
        assert memory_keyring.store[("da-media-browser", ai.KEYRING_ORIGIN_NAME)] == \
            "https://nano-gpt.com:443"

        # The No is remembered for that server: the next Save asks nothing (a question
        # asked at every Save is soon answered Yes without reading), and Settings says
        # the key is held back there, with Ask again….
        assert store.load_app_settings()[ai.SETTING_KEY_DECLINED] == "https://models.example:443"
        asked["answer"] = QMessageBox.Yes
        dialog = SettingsDialog(window)
        assert dialog.held_back.text() == (
            "The saved key is for https://nano-gpt.com, not sent to https://models.example. "
            "You said No to sending it there. To use a key there, paste it above, or ask "
            "again.")
        dialog.accept()
        assert len(asked["questions"]) == 1, "not asked again at Save"
        assert ai.load_settings()[ai.SETTING_KEY] == ""
        # Test, which sends it at once, asks all the same; and Ask again… does.
        dialog = SettingsDialog(window)
        dialog.privacy_checks[privacy.AI].setChecked(True)
        dialog.test()
        assert len(asked["questions"]) == 2
        dialog = SettingsDialog(window)
        dialog.ask_again.click()
        assert len(asked["questions"]) == 3
        assert dialog.held_back.text() == ("With Save, the saved key goes to "
                                           "https://models.example.")
        dialog.accept()
        assert len(asked["questions"]) == 3
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-abc"
        assert memory_keyring.store[("da-media-browser", ai.KEYRING_ORIGIN_NAME)] == \
            "https://models.example:443"
        assert ai.SETTING_KEY_DECLINED not in store.load_app_settings()

    def test_a_key_typed_beside_a_new_address_is_that_servers_with_no_question(
            self, window, memory_keyring, asked):
        from PySide6.QtWidgets import QMessageBox

        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        ai.store_key("sk-abc", ai.DEFAULT_BASE_URL)
        dialog = SettingsDialog(window)
        dialog.base_url.setText("http://192.168.1.5:8080/v1")
        dialog.key.setText("sk-local")
        asked["answer"] = QMessageBox.Yes     # to sending it unencrypted (below)
        dialog.accept()
        assert [question["title"] for question in asked["questions"]] == [
            "Send the key unencrypted?"], "not asked whether the saved key may go there"
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-local"
        # Kept as that endpoint's own ("Other"), one key per provider: Nano-GPT's is
        # still there for Nano-GPT.
        assert memory_keyring.store[("da-media-browser", "other-api-key-origin")] == \
            "http://192.168.1.5:8080"
        assert ai.stored_key(ai.NANOGPT) == "sk-abc"

    def test_a_key_over_plain_http_to_another_machine_is_asked_about_first(
            self, window, memory_keyring, asked):
        """Plain http to another machine on the network is allowed, but anyone on that
        network reads the key on the way: asked about first, No the default, as every DA
        app asks (the DA apps' security standard, Nov 2026). At Save, No keeps the
        dialog open; before Test, No sends nothing. Not asked about the key going there
        as Settings opened, nor to this computer itself."""
        from PySide6.QtWidgets import QMessageBox

        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        dialog = SettingsDialog(window)
        dialog.privacy_checks[privacy.AI].setChecked(True)
        dialog.base_url.setText("http://192.168.1.5:8080/v1")
        dialog.key.setText("sk-lan")
        jobs = list(dialog._jobs)       # the dialog's own, as it opened (sealed.available)
        dialog.test()
        (question,) = asked["questions"]
        assert question["title"] == "Send the key unencrypted?"
        assert "to another machine on your network: http://192.168.1.5:8080" in \
            question["text"]
        assert question["text"].endswith("No sends nothing.")
        assert question["default"] == QMessageBox.No
        assert "sk-lan" not in question["text"]
        assert dialog._jobs == jobs and dialog.status.text() == "Nothing was sent."
        dialog.accept()
        assert len(asked["questions"]) == 2
        assert dialog.status.text().startswith("Not saved: the key would have gone "
                                               "unencrypted")
        assert ai.stored_key(ai.OTHER) == "", "nothing saved"
        asked["answer"] = QMessageBox.Yes
        dialog.accept()
        assert len(asked["questions"]) == 3
        assert ai.stored_key(ai.OTHER) == "sk-lan"
        # Going there as Settings opened: not asked again; to this computer: never.
        again = SettingsDialog(window)
        again.accept()
        assert len(asked["questions"]) == 3
        local = SettingsDialog(window)
        local.base_url.setText("http://127.0.0.1:8080/v1")
        local.key.setText("sk-here")
        local.accept()
        assert len(asked["questions"]) == 3

    def test_a_key_already_going_over_plain_http_is_held_back_until_confirmed(
            self, window, memory_keyring, asked):
        """Nothing is taken as confirmed (the author, Nov 14 2026): a key set to go over
        plain http to another machine before this was asked is not sent - refused in
        words naming the server and where to confirm - until Confirm… is answered Yes and
        saved. Test asks about it even so; to this computer nothing is held."""
        from PySide6.QtWidgets import QMessageBox

        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        settings = store.load_app_settings()
        settings[ai.SETTING_BASE_URL] = "http://192.168.1.5:8080/v1"
        store.save_app_settings(settings)
        ai.store_key("sk-lan", "http://192.168.1.5:8080/v1")
        held = ai.load_settings()
        assert held[ai.SETTING_KEY] == "" and held[ai.KEY_IN_CLEAR_HELD]
        assert "plain http, unencrypted, to http://192.168.1.5:8080" in ai.not_ready(held)
        assert "Settings → AI, Confirm…" in ai.not_ready(held)
        assert ai.stored_key(ai.OTHER) == "sk-lan", "never deleted"

        dialog = SettingsDialog(window)
        dialog.privacy_checks[privacy.AI].setChecked(True)
        assert "would go over plain http" in dialog.held_back.text()
        asked["answer"] = QMessageBox.No
        dialog.test()
        assert [q["text"].endswith("No sends nothing.") for q in asked["questions"]] == [True]
        dialog.accept()
        assert len(asked["questions"]) == 1, "Save doesn't ask about it again"
        assert ai.SETTING_KEY_IN_CLEAR not in store.load_app_settings()
        assert ai.load_settings()[ai.SETTING_KEY] == ""

        again = SettingsDialog(window)
        asked["answer"] = QMessageBox.Yes
        again.confirm_in_clear.click()
        assert len(asked["questions"]) == 2
        assert "With Save, the saved key is sent" in again.held_back.text()
        again.accept()
        assert store.load_app_settings()[ai.SETTING_KEY_IN_CLEAR] == "http://192.168.1.5:8080"
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-lan"

        settings = store.load_app_settings()
        settings[ai.SETTING_BASE_URL] = "http://127.0.0.1:8080/v1"
        store.save_app_settings(settings)
        ai.store_key("sk-here", "http://127.0.0.1:8080/v1")
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-here"

    def test_nothing_is_asked_for_the_server_the_key_was_entered_for(
            self, window, memory_keyring, asked):
        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        ai.store_key("sk-abc", ai.DEFAULT_BASE_URL)
        dialog = SettingsDialog(window)
        dialog.base_url.setText("https://nano-gpt.com/api/v1/")
        dialog.model.setCurrentText("anthropic/claude-opus-5.5")
        dialog.accept()
        assert asked["questions"] == []
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-abc"

    def test_list_models_said_no_to_goes_without_the_key(self, window, memory_keyring,
                                                         asked, monkeypatch):
        from mediabrowser.gui.dialogs import settings_dialog
        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        ai.store_key("sk-abc", ai.DEFAULT_BASE_URL)
        jobs, keys = [], []
        monkeypatch.setattr(settings_dialog, "run_job",
                            lambda parent, work, **kwargs: jobs.append(work) or None)
        monkeypatch.setattr(ai, "list_models", lambda settings: keys.append(
            settings[ai.SETTING_KEY]) or [])
        dialog = SettingsDialog(window)
        dialog.privacy_checks[privacy.AI].setChecked(True)
        dialog.base_url.setText("https://models.example/v1")
        dialog.fetch_models()
        jobs[-1]()
        assert len(asked["questions"]) == 1 and keys == [""], "listed with no key"

    def test_a_keyring_that_refuses_keeps_the_dialog_open(self, window, monkeypatch):
        from keyring.errors import KeyringLocked

        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        def locked(name, value):
            raise KeyringLocked("dismissed")

        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        monkeypatch.setattr(creds, "set_secret", locked)
        dialog = SettingsDialog(window)
        dialog.key.setText("sk-abc")
        dialog.model.setCurrentText("anthropic/claude-opus-5.5")
        dialog.accept()
        assert dialog.result() != dialog.DialogCode.Accepted
        assert "keyring" in dialog.status.text()
        assert ai.load_settings()[ai.SETTING_MODEL] == ai.DEFAULT_MODEL, "nothing saved"

    def test_without_a_keyring_the_dialog_says_so(self, window, monkeypatch):
        import keyring
        from keyring.backends import fail
        from PySide6.QtWidgets import QLabel

        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        keyring.set_keyring(fail.Keyring())
        dialog = SettingsDialog(window)
        notes = " ".join(label.text() for label in dialog.findChildren(QLabel))
        assert "no keyring" in notes and ai.API_KEY_ENV in notes

    def test_listing_models_fills_the_box(self, app, window, monkeypatch):
        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        monkeypatch.setattr(ai, "list_models", lambda settings: [
            {"id": "anthropic/claude-sonnet-5", "name": "Claude Sonnet 5", "vision": True,
             "price": "$2 in / $10 out per million tokens",
             "note": "tested with this app - recommended"},
            {"id": "openai/gpt-x", "name": "GPT", "vision": True, "price": "", "note": ""},
        ])
        dialog = SettingsDialog(window)
        dialog.fetch_models()
        assert pump(app, lambda: dialog.model.count() == 2)
        assert dialog.status.text() == "2 models can look at pictures."
        dialog.model.setCurrentText("anthropic/claude-sonnet-5")
        assert dialog.model_note.text() == (
            "Claude Sonnet 5 · $2 in / $10 out per million tokens · "
            "tested with this app - recommended · Not private"
        )
        assert pump(app, lambda: _finished(dialog._jobs[-1][0]))

    def test_web_search_is_off_for_another_endpoint(self, app, window):
        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        dialog = SettingsDialog(window)
        assert dialog.search.isEnabled()
        dialog.base_url.setText("https://api.openai.com/v1")
        assert not dialog.search.isEnabled()

    def test_a_test_reports_the_answer(self, app, window, monkeypatch):
        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        monkeypatch.setattr(ai, "ping", lambda settings: "OK")
        dialog = SettingsDialog(window)
        dialog.key.setText("k")
        dialog.test()
        assert pump(app, lambda: dialog.status.text().endswith("answered: OK"))
        assert pump(app, lambda: _finished(dialog._jobs[-1][0]))


@pytest.fixture
def attested_tee(monkeypatch):
    """Privacy Mode with a TEE/ model, its sessions attesting against
    tests/test_attestation.py's fake nano-gpt - RedPill's gateway with its own report -
    and the chat endpoint streaming that fake's reply. Returns the fake."""
    from mediabrowser.core import netguard, privacy, private_ai
    from tests.test_attestation import FakeNanoGpt
    from tests.test_private_ai import Reply

    server = FakeNanoGpt(aci="bound", reply="OK")

    def session(settings):
        made = private_ai.PrivacySession(
            settings[ai.SETTING_BASE_URL], settings[ai.SETTING_KEY],
            settings[ai.SETTING_PRIVATE_MODEL], tee_factory=server.tee_client)
        made.listener = ai._attestation_listener(made)
        return made

    monkeypatch.setattr(ai, "_session", session)
    monkeypatch.setattr(netguard, "_transport", lambda request, timeout: Reply(
        server.stream(), {"Content-Type": "text/event-stream"}))
    monkeypatch.setenv(ai.API_KEY_ENV, "sk-1")
    settings = store.load_app_settings()
    settings.update({privacy.AI: True, ai.SETTING_PRIVACY_MODE: True,
                     ai.SETTING_PRIVATE_MODEL: "TEE/glm-5.3-flash"})
    store.save_app_settings(settings)
    return server


class TestTheMarksSayWhatTheyMean:
    """Each place a TEE/ reply's check is shown says what was attested and what the
    mark leaves to the gateway's word, in its tooltip (SealedLore 9af15c1)."""

    def test_settings_test(self, app, window, attested_tee):
        from mediabrowser.gui.dialogs.settings_dialog import SettingsDialog

        dialog = SettingsDialog(window)
        dialog.test()
        assert pump(app, lambda: "answered" in dialog.status.text())
        said = dialog.status.text()
        assert "TEE gateway attested (" in said and "the reply TEE, verified" in said
        # Shown as text (plain.tooltip): it carries RedPill's and nano-gpt's words.
        tip = dialog.status.toolTip()
        assert tip.startswith("<p style='white-space:pre-wrap'>") and "<b>" not in tip
        tip = html.unescape(tip.removeprefix("<p style='white-space:pre-wrap'>"))
        assert tip.startswith("Attested: RedPill's TEE gateway, which passes this model's "
                              "requests on")
        assert "TEE verified: signed by the attested key" in tip
        assert "in the clear" in tip
        assert pump(app, lambda: _finished(dialog._jobs[-1][0]))

    def test_detect_chapters_after_an_answer(self, app, window, tmp_path, measured,
                                             no_searching, attested_tee, model):
        from tests.test_attestation import SENT

        def answered(situation):
            # As the real one does on its way: the request's reply is checked.
            session = ai.session_of(dialog._ai_settings)
            session.ensure()
            session.check_reply("chatcmpl-42", sent_at=SENT,
                                body_hash="sha256:" + hashlib.sha256(
                                    attested_tee.stream()).hexdigest())
            return names_reply("Paper Lanterns", "Northbound", "Song 7")(situation)

        model["reply"] = answered
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        dialog.ask_ai()
        assert wait_for_answer(app, dialog)
        said = dialog.ai_hint.text()
        assert said.startswith("Answered by TEE/glm-5.3-flash: TEE gateway attested (")
        assert "the reply TEE, verified" in said
        import html
        tip = html.unescape(dialog.ai_hint.toolTip())      # gui/plain.tooltip's
        tip = tip.removeprefix("<p style='white-space:pre-wrap'>").removesuffix("</p>")
        assert tip.startswith("Attested: RedPill's TEE gateway")
        assert "TEE verified" in tip and "the gateway's word" in tip


class TestTheDiscMenuTab:
    @pytest.fixture
    def menu_stub(self, monkeypatch):
        from mediabrowser.core import menu_chapters

        state = {"read": 0, "asked": 0, "error": None}
        import threading
        state["holding"] = threading.Event()
        disc = menu_chapters.DiscMenu(
            pages=[menu_chapters.MenuPage("00006.m2ts", False, 0, None)],
            buttons=[menu_chapters.ChapterButton(1, 0, None, b""),
                     menu_chapters.ChapterButton(2, 0, None, b"")],
        )

        def read(video, progress_cb=None, cancel=None):
            state["read"] += 1
            if state["error"]:
                raise menu_chapters.MenuError(state["error"])
            return disc

        def ask(video, disc, settings, context="", translate=True, cancel=None):
            state["asked"] += 1
            state["cancel"] = cancel
            if state.get("hold"):
                state["holding"].set()
                state["hold"].wait(30)      # the server holds the request open
            chapters = [dict(c) for c in video["chapters"]]
            rows = []
            for i, (title, source, note) in enumerate([
                ("Opening", "ai", "not on the menu"),
                ("VELVETINE DEATH", "menu", menu_chapters.MENU_NOTE),
                ("Kagenami", "menu", menu_chapters.MENU_NOTE),
            ]):
                chapters[i].update(title=title, source=source)
                rows.append(ai_chapters.Row(i + 1, chapters[i]["start"], title, None,
                                            "high" if source == "menu" else "medium", note, False))
            return ai_chapters.Result(ai_chapters.NAME, chapters, rows, "", "", 3,
                                      "anthropic/claude-sonnet-5")

        monkeypatch.setattr(menu_chapters, "read", read)
        monkeypatch.setattr(menu_chapters, "ask", ask)
        return state

    def test_a_file_has_no_menu_tab_to_use(self, window, tmp_path, measured, no_searching):
        from mediabrowser.gui.dialogs.chapters_dialog import TAB_MENU, TAB_TRACKLIST

        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        assert not dialog.tabs.isTabEnabled(TAB_MENU)
        assert dialog.tabs.tabText(TAB_MENU) == "Extract Blu-ray Menu (not a Blu-ray)"
        assert dialog.tabs.currentIndex() == TAB_TRACKLIST

    def test_a_blu_ray_opens_on_its_menu(self, window, tmp_path, measured, no_searching):
        from mediabrowser.gui.dialogs.chapters_dialog import TAB_MENU

        video = file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0), kind="bluray")
        dialog = dialog_for(window, video)
        assert dialog.tabs.currentIndex() == TAB_MENU
        assert "disc's own menu" in dialog.status.text()
        assert dialog.result() is None

    def test_reading_names_the_chapters_the_menu_names(
        self, app, window, tmp_path, measured, no_searching, configured, menu_stub
    ):
        video = file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0), kind="bluray")
        window.data = store.default_library(str(tmp_path / "media"))
        window.data["videos"] = {"v": video}
        window.refresh_library()
        window.open_video("v")
        dialog = dialog_for(window, video)
        dialog.menu_button.click()
        assert pump(app, lambda: dialog._menu_result is not None)
        assert {key: menu_stub[key] for key in ("read", "asked", "error")} == {
            "read": 1, "asked": 1, "error": None}
        assert dialog.table_caption.text() == (
            "Names from the disc's menu, read by claude-sonnet-5"
        )
        assert dialog.status.text().startswith("2 chapter(s) named as the disc's menu names")
        assert dialog.menu_status.text() == "2 chapter(s) named from the menu."
        assert dialog.menu_button.text() == "Read It Again"
        window.apply_chapters_result(dialog)
        assert [(c["title"], c["source"]) for c in video["chapters"]] == [
            ("Opening", "ai"), ("VELVETINE DEATH", "menu"), ("Kagenami", "menu"),
        ]

    def test_the_reading_survives_a_look_at_another_tab(
        self, app, window, tmp_path, measured, no_searching, configured, menu_stub
    ):
        from mediabrowser.gui.dialogs.chapters_dialog import TAB_MENU, TAB_TRACKLIST

        dialog = dialog_for(
            window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0), kind="bluray")
        )
        dialog.read_menu()
        assert pump(app, lambda: dialog._menu_result is not None)
        dialog.tabs.setCurrentIndex(TAB_TRACKLIST)
        assert dialog.result() is None
        dialog.tabs.setCurrentIndex(TAB_MENU)
        assert dialog.result()[0] == "name"
        dialog.read_menu()  # again: the menu isn't read twice
        assert pump(app, lambda: menu_stub["asked"] == 2 and dialog._menu_job is None)
        assert menu_stub["read"] == 1

    def test_without_a_key_it_says_so_after_reading(
        self, app, window, tmp_path, measured, no_searching, menu_stub, monkeypatch
    ):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        dialog = dialog_for(
            window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0), kind="bluray")
        )
        dialog.read_menu()
        assert pump(app, lambda: "Settings → AI" in dialog.menu_status.text())
        assert dialog.menu_status.text().startswith("2 button(s) on 1 menu page(s) play 2 of")
        assert menu_stub["asked"] == 0 and dialog.menu_button.isEnabled()

    def test_stop_lets_go_of_a_reading_that_hasnt_come(
        self, app, window, tmp_path, measured, no_searching, configured, menu_stub
    ):
        import threading

        menu_stub["hold"] = threading.Event()
        dialog = dialog_for(
            window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0), kind="bluray")
        )
        try:
            dialog.read_menu()
            assert pump(app, menu_stub["holding"].is_set)
            assert dialog.stop_menu_button.isVisibleTo(dialog)
            assert not dialog.menu_button.isEnabled()
            dialog.stop_menu()
            assert menu_stub["cancel"].is_set(), "what the ask was handed is stopped"
            assert dialog.menu_button.isEnabled()
            assert not dialog.stop_menu_button.isVisibleTo(dialog)
            assert dialog.menu_status.text() == "Stopped - nothing was applied."
            menu_stub["hold"].set()
            pump(app, lambda: False, 0.3)
            assert dialog._menu_result is None and dialog.result() is None
            assert dialog.menu_status.text() == "Stopped - nothing was applied."
            # And it can be asked again, as before.
            menu_stub["hold"] = None
            dialog.read_menu()
            assert pump(app, lambda: dialog._menu_result is not None)
            assert menu_stub["read"] == 1 and menu_stub["asked"] == 2
            assert not menu_stub["cancel"].is_set()
            assert not dialog.stop_menu_button.isVisibleTo(dialog)
        finally:
            if menu_stub.get("hold"):
                menu_stub["hold"].set()

    def test_closing_the_dialog_stops_the_reading_too(
        self, app, window, tmp_path, measured, no_searching, configured, menu_stub
    ):
        import threading

        menu_stub["hold"] = threading.Event()
        dialog = dialog_for(
            window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0), kind="bluray")
        )
        try:
            dialog.read_menu()
            assert pump(app, menu_stub["holding"].is_set)
            dialog.reject()
            assert menu_stub["cancel"].is_set()
        finally:
            menu_stub["hold"].set()

    def test_stop_while_the_menu_is_read_lets_go_of_it(
        self, app, window, tmp_path, measured, no_searching, configured, menu_stub,
        monkeypatch
    ):
        import threading

        from mediabrowser.core import menu_chapters

        reading, release, cancels = threading.Event(), threading.Event(), []

        def read(video, progress_cb=None, cancel=None):
            cancels.append(cancel)
            reading.set()
            release.wait(30)            # a disc that is slow to read
            raise menu_chapters.Cancelled("cancelled")

        monkeypatch.setattr(menu_chapters, "read", read)
        dialog = dialog_for(
            window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0), kind="bluray")
        )
        try:
            dialog.read_menu()
            assert pump(app, reading.is_set)
            dialog.stop_menu()
            assert cancels[0].is_set() and dialog.menu_button.isEnabled()
            release.set()
            pump(app, lambda: False, 0.3)
            assert dialog.menu_status.text() == "Stopped - nothing was applied."
            assert menu_stub["asked"] == 0
        finally:
            release.set()

    def test_no_menu_is_explained(
        self, app, window, tmp_path, measured, no_searching, configured, menu_stub
    ):
        menu_stub["error"] = (
            "This disc's menus are written in Java (BD-J), which can't be read yet."
        )
        dialog = dialog_for(
            window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0), kind="bluray")
        )
        dialog.read_menu()
        assert pump(app, lambda: "Java" in dialog.menu_status.text())
        assert dialog.menu_button.isEnabled() and dialog.result() is None


class TestStoppingTheAsk:
    def test_stop_lets_go_of_an_answer_that_hasnt_come(
        self, app, window, tmp_path, measured, no_searching, configured, monkeypatch
    ):
        import threading

        release, asked = threading.Event(), threading.Event()
        cancels = []

        def run(situation, settings, progress_cb=None, cancel=None, **kwargs):
            cancels.append(cancel)
            asked.set()
            release.wait(30)        # the server holds the request open
            return names_reply("Opening", "Lantern", "Harbor")(situation)

        monkeypatch.setattr(ai_chapters, "run", run)
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        try:
            dialog.ask_ai()
            assert asked.wait(5)
            assert dialog.stop_ai_button.isVisibleTo(dialog)
            assert not dialog.ask_ai_button.isEnabled()
            dialog.stop_ai()
            assert cancels[0].is_set()
            assert dialog.ask_ai_button.isEnabled()
            assert not dialog.stop_ai_button.isVisibleTo(dialog)
            assert dialog.ai_hint.text() == "Stopped - nothing was applied."
            release.set()
            pump(app, lambda: False, 0.3)
            assert dialog._ai_result is None      # the late answer isn't taken
            assert dialog.ai_hint.text() == "Stopped - nothing was applied."
        finally:
            release.set()

    def test_closing_the_dialog_stops_the_ask_too(
        self, app, window, tmp_path, measured, no_searching, configured, monkeypatch
    ):
        import threading

        release, asked = threading.Event(), threading.Event()
        cancels = []

        def run(situation, settings, progress_cb=None, cancel=None, **kwargs):
            cancels.append(cancel)
            asked.set()
            release.wait(30)
            raise ai.AIError("too late")

        monkeypatch.setattr(ai_chapters, "run", run)
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        try:
            dialog.ask_ai()
            assert asked.wait(5)
            dialog.reject()
            assert cancels[0].is_set()
        finally:
            release.set()
