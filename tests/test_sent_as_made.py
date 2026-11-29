# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""What Was Sent lists every request as it is made: the moment it goes, stamped
with that time, as waiting; then the same entry is brought up to date when its
answer, failure or Stop comes. Until 2026-11-29 a request was listed only once
its answer had come, and timed then: one still out wasn't on the list, and one
stopped read as sent, at its late answer's time (seen live in Detect Chapters).
"""

import json
import threading
import time

import pytest

from mediabrowser.core import ai, artwork, musicbrainz, netguard, outbound, privacy, setlistfm
from tests.test_private_ai import (
    SEALED_MODEL,
    FakeSealed,
    Reply,
    client_installed,  # noqa: F401 - the sealed client, as far as problems() asks
    private_settings,
)

CHAT_REPLY = {"id": "chatcmpl-9", "choices": [{"message": {"content": '{"ok": true}'}}]}


class Held:
    """The network, holding each request until the test lets it go: what was
    sent, and an event for each request that has reached it."""

    def __init__(self, reply):
        self.reply = reply
        self.sent = []
        self.arrived = threading.Event()
        self.go = threading.Event()

    def transport(self, request, timeout):
        self.sent.append(request.full_url)
        self.arrived.set()
        assert self.go.wait(10), "the test never let the request go"
        return Reply(self.reply)


@pytest.fixture
def held(monkeypatch):
    def hold(reply):
        net = Held(reply)
        monkeypatch.setattr(netguard, "_transport", net.transport)
        return net
    return hold


def in_the_background(fn):
    """fn() on a thread of its own: (the thread, what it raised or returned)."""
    outcome = {}

    def run():
        try:
            outcome["value"] = fn()
        except Exception as exc:  # noqa: BLE001 - looked at by the test
            outcome["value"] = exc

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, outcome


def plain_settings():
    return ai.settings_from({privacy.AI: True, ai.SETTING_KEY: "sk-1"})


def ask_the_ai(cancel=None):
    return lambda: ai.chat([{"role": "user", "content": "Glass Harbor"}], plain_settings(),
                           cancel=cancel)


REQUESTS = {
    "the AI": (ask_the_ai(), CHAT_REPLY, "Nano-GPT"),
    "MusicBrainz": (lambda: musicbrainz._get("release", {"query": "Glass Harbor"}, "json"),
                    {"releases": []}, "MusicBrainz"),
    "setlist.fm": (lambda: setlistfm._get("search/setlists", {"artistName": "Glass Harbor"},
                                          key="k-123"),
                   {"setlist": []}, "setlist.fm"),
    "the Cover Art Archive": (
        lambda: artwork._from_cover_art_archive(
            "0b9e0c2c-6a7e-4c47-9e33-7f1c8a3c2b11", artwork.config.ARTWORK_DIR / "c.jpg"),
        {"not": "a picture"}, "Cover Art Archive"),
}


@pytest.fixture(autouse=True)
def no_waiting_between_requests(monkeypatch):
    monkeypatch.setattr(musicbrainz, "_last_request_time", -1e9)
    monkeypatch.setattr(setlistfm, "_last_request_time", -1e9)


class TestListedAsItGoes:
    @pytest.mark.parametrize("name", REQUESTS)
    def test_a_request_is_listed_the_moment_it_goes_and_waits_for_its_answer(
            self, name, held, tmp_path, monkeypatch):
        monkeypatch.setattr(artwork.config, "ARTWORK_DIR", tmp_path)
        call, reply, service = REQUESTS[name]
        net = held(reply)
        before = time.time()
        thread, _outcome = in_the_background(call)
        assert net.arrived.wait(5)
        (going,) = outbound.entries()
        assert going.service == service and going.outcome == outbound.WAITING
        assert before <= going.when <= time.time()
        net.go.set()
        thread.join(10)
        (done,) = outbound.entries()
        assert done.seq == going.seq and done.when == going.when, "the same entry, as it went"
        assert done.outcome == outbound.SENT

    def test_a_failure_is_the_same_entry_failed(self, monkeypatch):
        def transport(request, timeout):
            raise OSError("the network has gone")

        monkeypatch.setattr(netguard, "_transport", transport)
        with pytest.raises(musicbrainz.MusicBrainzError):
            musicbrainz._get("release", {"query": "Glass Harbor"}, "json")
        (entry,) = outbound.entries()
        assert entry.outcome == outbound.FAILED and "the network has gone" in entry.detail

    def test_an_unexpected_error_leaves_nothing_waiting(self, monkeypatch):
        import http.client

        def transport(request, timeout):
            raise http.client.IncompleteRead(b"")

        monkeypatch.setattr(netguard, "_transport", transport)
        with pytest.raises(http.client.HTTPException):
            musicbrainz._get("release", {"query": "Glass Harbor"}, "json")
        (entry,) = outbound.entries()
        assert entry.outcome == outbound.FAILED and "IncompleteRead" in entry.detail

    def test_a_request_finished_after_the_list_was_cleared_isnt_listed_again(self, held):
        net = held(CHAT_REPLY)
        thread, _outcome = in_the_background(ask_the_ai())
        assert net.arrived.wait(5)
        outbound.clear()
        net.go.set()
        thread.join(10)
        assert outbound.entries() == []


class TestStopped:
    def test_stop_while_it_is_out_says_so_at_once_and_keeps_it(self, held):
        net = held(CHAT_REPLY)
        stop = outbound.Stop()
        thread, outcome = in_the_background(ask_the_ai(stop))
        assert net.arrived.wait(5)
        stop.set()
        (entry,) = outbound.entries()
        assert entry.outcome == outbound.STOPPED, "stopped as Stop is pressed, not later"
        assert entry.detail == outbound.STOPPED_WHILE_OUT
        net.go.set()
        thread.join(10)
        (late,) = outbound.entries()
        assert (late.seq, late.outcome, late.detail) == (
            entry.seq, outbound.STOPPED, outbound.STOPPED_WHILE_OUT)
        assert outcome["value"] == '{"ok": true}', "the call itself is its caller's to drop"

    def test_a_stopped_sealed_request_keeps_nothing_of_its_reply(self, endpoint):
        go, sealing = threading.Event(), threading.Event()

        class Slow(FakeSealed):
            def request(self, model, payload):
                sealing.set()
                assert go.wait(10)
                return super().request(model, payload)

        settings = private_settings(model=SEALED_MODEL, sealed_client=Slow())
        stop = outbound.Stop()
        thread, _outcome = in_the_background(
            lambda: ai.chat([{"role": "user", "content": "Glass Harbor"}], settings,
                            cancel=stop))
        assert sealing.wait(5)
        check, going = outbound.entries()
        assert check.protection == outbound.CHECK and check.outcome == outbound.SENT
        assert going.protection == outbound.SEALED and going.outcome == outbound.WAITING
        stop.set()
        go.set()
        thread.join(10)
        _check, stopped = outbound.entries()
        assert stopped.outcome == outbound.STOPPED
        assert stopped.detail == outbound.STOPPED_WHILE_OUT, "no attestation or receipt words"

    def test_an_attestation_is_listed_as_it_goes(self, endpoint):
        go, attesting = threading.Event(), threading.Event()

        class SlowToAttest(FakeSealed):
            def attest(self, model):
                attesting.set()
                assert go.wait(10)
                return super().attest(model)

        settings = private_settings(model=SEALED_MODEL, sealed_client=SlowToAttest())
        thread, _outcome = in_the_background(
            lambda: ai.chat([{"role": "user", "content": "Glass Harbor"}], settings))
        assert attesting.wait(5)
        (check,) = outbound.entries()
        assert (check.protection, check.outcome) == (outbound.CHECK, outbound.WAITING)
        go.set()
        thread.join(10)
        check_done, sent = outbound.entries()
        assert check_done.seq == check.seq and check_done.outcome == outbound.SENT
        assert "router-0.tinfoil.sh" in check_done.detail
        assert sent.outcome == outbound.SENT

    def test_a_stop_set_before_it_finishes_but_after_it_went_says_stopped(self, held):
        # Stop pressed while the request was being listed: told of when it finishes.
        net = held(CHAT_REPLY)
        stop = outbound.Stop()
        thread, _outcome = in_the_background(ask_the_ai(stop))
        assert net.arrived.wait(5)
        threading.Event.set(stop)       # the event set, outbound not yet told
        net.go.set()
        thread.join(10)
        (entry,) = outbound.entries()
        assert entry.outcome == outbound.STOPPED

    def test_another_event_changes_nothing_here(self, held):
        # Identify's: its run finishes the video it is on, answers and all.
        net = held(CHAT_REPLY)
        other = threading.Event()
        thread, _outcome = in_the_background(ask_the_ai(other))
        assert net.arrived.wait(5)
        other.set()
        net.go.set()
        thread.join(10)
        (entry,) = outbound.entries()
        assert entry.outcome == outbound.SENT


class TestTheWindow:
    def test_a_row_is_brought_up_to_date_in_its_place(self, app):
        from mediabrowser.gui.dialogs.sent_dialog import SentDialog

        dialog = SentDialog()
        try:
            entry = outbound.begin("MusicBrainz", "https://musicbrainz.org/ws/2/release",
                                   "a search for Glass Harbor", outbound.CLEAR, "over https")
            app.processEvents()
            assert dialog.tree.topLevelItemCount() == 1
            row = dialog.tree.topLevelItem(0)
            shown_at = row.text(0)
            assert row.text(4) == "waiting…"
            assert "1 waiting for an answer" in dialog.summary.text()
            dialog.tree.setCurrentItem(row)
            assert "Result: waiting for its answer" in dialog.details.toPlainText()
            outbound.finish(entry)
            app.processEvents()
            assert dialog.tree.topLevelItemCount() == 1
            assert (row.text(0), row.text(4)) == (shown_at, "sent")
            assert "Result: sent" in dialog.details.toPlainText()
            assert "waiting" not in dialog.summary.text()
        finally:
            dialog.close()

    def test_it_says_what_was_stopped_and_whether_it_went(self, app):
        from mediabrowser.gui.dialogs.sent_dialog import describe, summary

        stop = outbound.Stop()
        outbound.begin("Nano-GPT", "https://nano-gpt.com/api/v1/chat/completions",
                       "1,200 characters of text", outbound.CLEAR, "Sends it", stop=stop)
        outbound.record("Nano-GPT", "https://nano-gpt.com/api/v1/chat/completions",
                        "1,200 characters of text", outbound.CLEAR, "Not sent",
                        outbound.STOPPED_UNSENT, outbound.STOPPED_BEFORE)
        stop.set()
        out, unsent = outbound.entries()
        assert summary([out, unsent]).endswith(
            "; 1 stopped before it was sent, 1 stopped while out.")
        assert "Result: stopped while it was out - Stop was pressed while it was out" \
            in describe(out)
        assert "Result: stopped, and nothing was sent - Stopped before it was sent" \
            in describe(unsent)

    def test_the_status_bar_says_a_request_is_on_its_way(self, app, window):
        status = window.network_status
        entry = outbound.begin("MusicBrainz", "https://musicbrainz.org/ws/2/release",
                               "a search for Glass Harbor", outbound.CLEAR, "over https")
        app.processEvents()
        assert status.text() == "Sending to musicbrainz.org…"
        outbound.finish(entry)
        app.processEvents()
        assert status.text() == "Sent to musicbrainz.org"


class TestDetectChaptersStop:
    def test_stop_lists_the_request_out_as_stopped_at_once(
            self, app, window, tmp_path, measured, no_searching, held, monkeypatch):
        from tests.test_chapters_dialog import dialog_for, file_video, pump

        monkeypatch.setenv(ai.API_KEY_ENV, "test-key")
        net = held({"id": "c1", "choices": [{"message": {"content": json.dumps(
            {"show": "Glass Harbor", "chapters": [{"chapter": 1, "title": "Opening"}],
             "notes": ""})}}]})
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0)))
        try:
            dialog.ai_frames_check.setChecked(False)
            dialog.ask_ai()
            assert pump(app, net.arrived.is_set)
            (going,) = outbound.entries()
            assert going.outcome == outbound.WAITING
            assert going.purpose.startswith("Detect Chapters: ")
            dialog.stop_ai()
            (stopped,) = outbound.entries()
            assert stopped.outcome == outbound.STOPPED
            net.go.set()
            pump(app, lambda: False, 0.5)
            (late,) = outbound.entries()
            assert late.outcome == outbound.STOPPED and dialog._ai_result is None
        finally:
            net.go.set()
            dialog.reject()


@pytest.fixture
def endpoint(monkeypatch):
    sent = []

    def transport(request, timeout):
        sent.append(request.full_url)
        return Reply(CHAT_REPLY)

    monkeypatch.setattr(netguard, "_transport", transport)
    return sent


class TestReadTheMenuStop:
    def test_stop_lists_the_menus_request_out_as_stopped_at_once(
            self, app, window, tmp_path, measured, no_searching, held, monkeypatch):
        from mediabrowser.core import menu_chapters
        from tests.test_chapters_dialog import dialog_for, file_video, pump

        monkeypatch.setenv(ai.API_KEY_ENV, "test-key")
        disc = menu_chapters.DiscMenu(
            pages=[menu_chapters.MenuPage("00006.m2ts", False, 0, b"\xff\xd8page")],
            buttons=[menu_chapters.ChapterButton(i, 0, None, b"\xff\xd8button")
                     for i in range(2)])
        monkeypatch.setattr(menu_chapters, "read", lambda video, progress_cb=None,
                            cancel=None: disc)
        net = held({"id": "c1", "choices": [{"message": {"content": json.dumps(
            {"buttons": [{"button": 1, "title": "Lantern Song"}]})}}]})
        dialog = dialog_for(window, file_video(tmp_path, 900.0, starts=(0.0, 300.0, 600.0),
                                               kind="bluray"))
        try:
            dialog.read_menu()
            assert pump(app, net.arrived.is_set)
            (going,) = outbound.entries()
            assert going.outcome == outbound.WAITING
            dialog.stop_menu()
            (stopped,) = outbound.entries()
            assert stopped.outcome == outbound.STOPPED
            net.go.set()
            pump(app, lambda: False, 0.5)
            (late,) = outbound.entries()
            assert late.outcome == outbound.STOPPED and dialog._menu_result is None
        finally:
            net.go.set()
            dialog.reject()
