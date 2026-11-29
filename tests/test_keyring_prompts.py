# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""A locked keyring's password prompt is raised only by something the user does
that needs a key: Settings' Unlock…, or a button that sends to the AI while the
AI is allowed. Opening a window - Detect Chapters, Read the Menu's tab, Settings,
Identify Library, Romanise - only asks whether the keyring is locked, which raises
nothing. Until 2026-11-29 opening Detect Chapters raised the prompt (seen on the
CachyOS VM, KDE Wallet closed), and it stayed up after the app quit."""

import threading
import time

import pytest

from mediabrowser.core import ai, creds, privacy, store
from tests.test_no_waiting import PromptingKeyring, prompting  # noqa: F401 - fixture

KEY = ai.KEY_SLOTS[ai.NANOGPT][0]


@pytest.fixture
def locked(prompting, monkeypatch):  # noqa: F811 - the fixture imported above
    """A locked keyring holding a Nano-GPT key, no key in the environment."""
    monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
    prompting.store[(creds.SERVICE, KEY)] = "sk-kept"
    return prompting


def settle(app=None, until=lambda: creds._current is None, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if app is not None:
            app.processEvents()
        if until():
            return True
        time.sleep(0.01)
    return until()


def ai_off():
    settings = store.load_app_settings()
    privacy.set_allowed(settings, privacy.AI, False)
    store.save_app_settings(settings)


class TestUnlock:
    def test_unlock_raises_one_prompt_and_says_when_it_is_answered(self, locked):
        assert creds.backend_error() == creds.LOCKED_SAID and locked.prompts == []
        told, other = [], []
        assert creds.unlock(told.append) == creds.ASKED
        assert settle(until=lambda: len(locked.prompts) == 1)
        assert creds.unlock(told.append) == creds.WAITING, "pressed again: the same prompt"
        assert creds.unlock(other.append) == creds.WAITING, "another window: the same one"
        start = time.monotonic()
        with pytest.raises(creds.Unlocking, match="asks for its password"):
            creds.get_secret(KEY, unlock=True)
        assert time.monotonic() - start < 0.3 and len(locked.prompts) == 1, "never a second"
        assert creds.unlocking()
        locked.answer.set()                     # its password given
        assert settle(until=lambda: (told, other) == ([True], [True])), "each told once"
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-kept", "read with no prompt now"
        assert creds.unlock(told.append) == creds.OPEN_ALREADY and len(locked.prompts) == 1

    def test_a_cancelled_prompt_says_it_stayed_locked(self, locked):
        locked.cancel = True
        creds.backend_error()
        told = []
        assert creds.unlock(told.append) == creds.ASKED
        assert settle(until=lambda: len(locked.prompts) == 1)
        locked.answer.set()
        assert settle(until=lambda: told == [False])
        assert ai.load_settings()[ai.SETTING_KEY] == "" and creds.found_locked()

    def test_with_the_ai_switched_off_the_key_isnt_read_at_all(self, locked, monkeypatch):
        ai_off()
        asked = []
        monkeypatch.setattr(creds, "get_secret", lambda *a, **k: asked.append(a))
        settings = ai.load_settings(unlock=True)
        assert asked == [] and locked.prompts == []
        assert not ai.key_locked(settings) and ai.not_ready(settings) == privacy.OFF[privacy.AI]


class TestDetectChapters:
    def dialog(self, window, tmp_path, kind="file"):
        from tests.test_chapters_dialog import dialog_for, file_video

        return dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0),
                                             kind=kind))

    def test_opening_it_raises_no_prompt(self, app, window, tmp_path, measured,
                                         no_searching, locked):
        dialog = self.dialog(window, tmp_path)
        assert locked.prompts == []
        assert dialog.ask_ai_button.isEnabled(), "Ask AI is there to ask it to unlock"
        assert dialog.ai_hint.text().startswith("The keyring is locked")
        assert dialog.figure_button.isEnabled()
        dialog.reject()

    def test_ask_ai_raises_one_prompt_and_the_key_is_read_once_answered(
            self, app, window, tmp_path, measured, no_searching, locked, monkeypatch):
        from mediabrowser.core import ai_chapters
        from mediabrowser.gui import unlock

        asked, release = [], threading.Event()
        monkeypatch.setattr(ai_chapters, "run", lambda situation, settings, **k:
                            asked.append(settings[ai.SETTING_KEY]) or release.wait(10))
        dialog = self.dialog(window, tmp_path)
        dialog.ask_ai()
        assert settle(app, lambda: len(locked.prompts) == 1)
        assert dialog.ai_hint.text() == unlock.asked("Ask AI") and asked == []
        dialog.ask_ai()                         # pressed again while it is up
        assert dialog.ai_hint.text() == unlock.waiting("Ask AI")
        assert len(locked.prompts) == 1, "never a second"
        locked.answer.set()
        assert settle(app, lambda: dialog.ai_hint.text() == unlock.unlocked("Ask AI"))
        assert asked == [], "nothing sent until it is pressed again"
        dialog.ask_ai()
        assert settle(app, lambda: asked == ["sk-kept"])
        release.set()                           # the job ends: nothing is left running
        from mediabrowser.gui import worker
        assert settle(app, lambda: not worker._live)
        dialog.reject()

    def test_just_figure_it_out_asks_it_to_unlock_too(self, app, window, tmp_path, measured,
                                                      no_searching, locked):
        from mediabrowser.gui import unlock

        dialog = self.dialog(window, tmp_path)
        dialog.figure_it_out()
        assert settle(app, lambda: len(locked.prompts) == 1)
        assert dialog.figure_note.text() == unlock.asked("Just Figure It Out")
        assert dialog._figure_job is None
        dialog.reject()

    def test_with_the_ai_off_ask_ai_raises_none(self, app, window, tmp_path, measured,
                                                no_searching, locked):
        ai_off()
        dialog = self.dialog(window, tmp_path)
        assert not dialog.ask_ai_button.isEnabled()
        dialog.ask_ai()
        dialog.figure_it_out()
        settle(app, lambda: False, 0.3)
        assert locked.prompts == []
        dialog.reject()

    def test_read_the_menu_asks_it_to_unlock_before_the_ai_reads(
            self, app, window, tmp_path, measured, no_searching, locked, monkeypatch):
        from mediabrowser.core import ai_chapters, menu_chapters
        from mediabrowser.gui import unlock

        disc = menu_chapters.DiscMenu(
            pages=[menu_chapters.MenuPage("00006.m2ts", False, 0, None)],
            buttons=[menu_chapters.ChapterButton(i, 0, None, b"") for i in range(2)])
        asked = []
        monkeypatch.setattr(menu_chapters, "read", lambda video, **k: disc)
        def ask(video, *a, **k):
            asked.append(video["path"])
            return ai_chapters.Result(ai_chapters.NAME, [dict(c) for c in video["chapters"]],
                                      [], "", "", 0, ai.DEFAULT_MODEL)

        monkeypatch.setattr(menu_chapters, "ask", ask)
        dialog = self.dialog(window, tmp_path, kind="bluray")
        assert locked.prompts == [], "the menu's tab opens with none"
        assert "Read the Menu asks for its password first" in dialog.menu_status.text()
        dialog.read_menu()
        assert settle(app, lambda: len(locked.prompts) == 1)
        assert dialog.menu_status.text().endswith(unlock.asked("Read the Menu"))
        assert asked == [] and dialog.menu_button.isEnabled()
        locked.answer.set()
        assert settle(app, lambda: unlock.unlocked("Read the Menu") in dialog.menu_status.text())
        dialog.read_menu()
        assert settle(app, lambda: len(asked) == 1)
        dialog.reject()


class TestSettings:
    def test_opening_raises_no_prompt_and_unlock_raises_one(self, app, window, locked):
        from mediabrowser.gui.dialogs.settings_dialog import TAB_AI, SettingsDialog

        dialog = SettingsDialog(window, TAB_AI)
        try:
            assert locked.prompts == []
            assert dialog.key.text() == "" and dialog.unlock_button.isVisibleTo(dialog)
            assert dialog.unlock_note.text().startswith("The keyring is locked")
            dialog.unlock_button.click()
            assert settle(app, lambda: len(locked.prompts) == 1)
            assert not dialog.unlock_button.isEnabled()
            dialog._unlock()                    # pressed again: the same prompt
            assert len(locked.prompts) == 1
            locked.answer.set()
            assert settle(app, lambda: dialog.key.text() == "sk-kept")
            assert not dialog.unlock_button.isVisibleTo(dialog)
            assert dialog.unlock_note.text() == "The keyring is unlocked: the saved keys are read."
        finally:
            dialog.reject()

    def test_saved_while_locked_it_deletes_no_key_and_raises_no_prompt(self, app, window,
                                                                         locked):
        from mediabrowser.gui.dialogs.settings_dialog import TAB_AI, SettingsDialog

        dialog = SettingsDialog(window, TAB_AI)
        dialog.accept()
        assert locked.prompts == []
        assert locked.store[(creds.SERVICE, KEY)] == "sk-kept"

    def test_a_cancelled_prompt_offers_unlock_again(self, app, window, locked):
        from mediabrowser.gui.dialogs.settings_dialog import TAB_AI, SettingsDialog

        locked.cancel = True
        dialog = SettingsDialog(window, TAB_AI)
        try:
            dialog.unlock_button.click()
            assert settle(app, lambda: len(locked.prompts) == 1)
            locked.answer.set()
            assert settle(app, lambda: dialog.unlock_button.isEnabled())
            assert "stayed locked" in dialog.unlock_note.text() and dialog.key.text() == ""
        finally:
            dialog.reject()


class TestOtherAIWindows:
    def test_identify_library_and_romanise_open_with_no_prompt(self, app, window, tmp_path,
                                                                locked):
        from mediabrowser.gui.dialogs.identify_dialog import IdentifyDialog
        from mediabrowser.gui.dialogs.translate_dialog import TranslateDialog
        from tests.test_chapters_dialog import file_video

        video = file_video(tmp_path, 900.0, starts=(0.0, 300.0))
        video["chapters"][0]["title"] = "Lantern Song"
        identify = IdentifyDialog(window)
        romanise = TranslateDialog(window, video)
        assert locked.prompts == []
        assert romanise.romanise_button.isEnabled()
        romanise.start()
        assert settle(app, lambda: len(locked.prompts) == 1)
        assert "Romanise again" in romanise.status.text()
        identify.reject()
        romanise.reject()
