# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Models that take only so many pictures in a request, or not every setting it asks
with, or that are no longer there: what is asked instead, and what is said. The network
is faked at urllib; the sheets of frames are made by the real ffmpeg."""

import io
import json
import shutil
import subprocess
import threading
import urllib.error

import pytest

from mediabrowser.core import (
    ai,
    ai_chapters,
    ai_musicbrainz,
    autoname,
    frames,
    menu_chapters,
    outbound,
    privacy,
    store,
)
from tests.test_ai import FakeResponse
from tests.test_ai_chapters import chapters, video

TOO_MANY = ("This request includes {sent} image inputs. A maximum of {limit} image inputs is "
            "allowed per request. Reduce the number of images and try again.")
VAGUE = "Invalid request parameters. Please check your input and try again."
JPEG = b"\xff\xd8jpeg"


def settings(model="anthropic/claude-sonnet-5"):
    return ai.settings_from({ai.SETTING_KEY: "k", ai.SETTING_MODEL: model})


def pictures_in(messages):
    return sum(part["type"] == "image_url" for message in messages
               if isinstance(message["content"], list) for part in message["content"])


def text_in(messages):
    return "\n".join(part["text"] for part in messages[-1]["content"] if part["type"] == "text")


@pytest.fixture
def server(monkeypatch):
    """Nano-GPT as `answer(body)` has it - a reply's text, or (status, message) to refuse
    with - and its list of models as `models` does."""
    class Server:
        asked: list = []
        lists: list = []
        models = [{"id": "anthropic/claude-sonnet-5", "aliases": []}]

        def answer(self, body):
            return '{"ok": true}'

    fake = Server()
    fake.asked, fake.lists = [], []

    def urlopen(request, timeout=None):
        if request.data is None:
            fake.lists.append(request)
            return FakeResponse(json.dumps({"data": fake.models}).encode())
        body = json.loads(request.data)
        fake.asked.append(body)
        said = fake.answer(body)
        if isinstance(said, tuple):
            raise urllib.error.HTTPError(request.full_url, said[0], "Refused", {}, io.BytesIO(
                json.dumps({"error": {"message": said[1]}}).encode()))
        return FakeResponse(json.dumps({"choices": [{"message": {"content": said}}]}).encode())

    monkeypatch.setattr(ai.urllib.request, "urlopen", urlopen)
    return fake


class TestTheLimitInARefusal:
    @pytest.mark.parametrize("message, sent, limit", [
        (TOO_MANY.format(sent=11, limit=10), 11, 10),
        ("At most 5 image(s) may be provided in one prompt.", 24, 5),
        ("too many images and documents: 101 + 0 > 100", 101, 100),
        ("You can send up to 16 images per request", 40, 16),
        ("The maximum image size is 5 MB", 11, None),
        ("Image dimensions exceed the maximum of 8000 pixels", 9000, None),
        ("A maximum of 10 image inputs is allowed per request", 10, None),
        ("maximum of 10 requests a minute", 11, None),
        ("You may send at most 5 image requests per minute", 11, None),
        ("Image rate limit reached: limit 5", 11, None),
        (VAGUE, 11, None),
    ])
    def test_is_read_where_it_is_one(self, message, sent, limit):
        assert ai.picture_limit_said(message, sent) == limit

    def test_is_remembered_for_that_model_alone(self, server):
        server.answer = lambda body: (400, TOO_MANY.format(sent=3, limit=2))
        messages = [{"role": "user", "content": [ai.image_part(JPEG)] * 3}]
        with pytest.raises(ai.TooManyPictures) as caught:
            ai.chat(messages, settings())
        assert caught.value.limit == 2 and len(server.asked) == 1
        assert ai.picture_limit(settings()) == 2
        assert ai.picture_limit(settings("openai/other")) is None
        assert server.lists == [], "it said what was wrong: nothing to look up"


    @pytest.mark.parametrize("status", [429, 402, 503])
    def test_a_refusal_for_another_reason_isnt_one(self, server, status):
        """Only a request refused as wrong says what the model takes: "limited to 5 images"
        with a 429 is how many a minute, and was kept as the model's limit until the app
        was closed."""
        server.answer = lambda body: (status, "You are limited to 5 images for now")
        with pytest.raises(ai.AIError) as caught:
            menu_chapters.ask(title(11), menu(10), settings())
        assert not isinstance(caught.value, ai.TooManyPictures)
        assert len(server.asked) == 1 and ai.picture_limit(settings()) is None


class TestSettingsAModelDoesntTake:
    def test_it_is_asked_once_more_without_them_and_then_never_with(self, server):
        server.answer = lambda body: (400, VAGUE) if "temperature" in body else "fine"
        ask = [{"role": "user", "content": "hi"}]
        assert ai.chat(ask, settings()) == "fine"
        first, second = server.asked
        assert all(extra in first for extra in ai.EXTRAS)
        assert not any(extra in second for extra in ai.EXTRAS)
        assert second["messages"] == first["messages"] and second["max_tokens"]
        assert [e.outcome for e in outbound.entries()] == [outbound.FAILED, outbound.SENT]
        ai.chat(ask, settings())
        assert len(server.asked) == 3

    def test_a_refusal_for_anything_else_isnt_asked_again(self, server):
        server.answer = lambda body: (400, "Your prompt is too long for this one")
        with pytest.raises(ai.AIError, match="too long"):
            ai.chat([], settings())
        assert len(server.asked) == 1 and server.lists == []

    def test_nothing_is_asked_again_once_stopped(self, server):
        cancel = threading.Event()

        def answer(body):
            cancel.set()
            return 400, VAGUE

        server.answer = answer
        with pytest.raises(ai.Stopped):
            ai.chat([], settings(), cancel=cancel)
        assert len(server.asked) == 1


class TestSettingsChangedWhileItWasAsked:
    """Asked once more, a request is held to Settings as they are then, as it was the
    first time: what was switched off meanwhile is off for it."""

    ASK = [{"role": "user", "content": "hi"}]

    def refused_after(self, server, **changed):
        """The model refuses the first request for its settings, once `changed` is saved."""
        def answer(body):
            if len(server.asked) == 1:
                saved = store.load_app_settings()
                saved.update(changed)
                store.save_app_settings(saved)
                return 400, VAGUE
            return "fine"

        server.answer = answer

    @pytest.mark.parametrize("changed, said", [
        ({privacy.AI: False}, "Settings → Privacy"),
        ({ai.SETTING_PRIVACY_MODE: True}, "Privacy Mode was switched on"),
    ])
    def test_it_doesnt_go_again(self, server, changed, said):
        self.refused_after(server, **changed)
        with pytest.raises(ai.NotConfigured, match=said):
            ai.chat(self.ASK, settings())
        assert len(server.asked) == 1 and server.lists == []

    def test_nor_with_a_web_search_switched_off(self, server):
        self.refused_after(server, **{privacy.WEB_SEARCH: False})
        assert ai.chat(self.ASK, settings(), online=True) == "fine"
        assert [":online" in body["model"] for body in server.asked] == [True, False]

    def test_nor_is_the_list_of_models_looked_up(self, server):
        def answer(body):
            store.save_app_settings({privacy.AI: False})
            return 404, "not found"

        server.answer = answer
        with pytest.raises(ai.AIError, match="not found"):
            ai.chat(self.ASK, settings())
        assert server.lists == []


class TestAModelThatIsGone:
    def test_is_said_to_be(self, server):
        server.answer = lambda body: (400, VAGUE)
        with pytest.raises(ai.AIError) as caught:
            ai.chat([], settings("acme/old-model"))
        assert VAGUE in str(caught.value)
        assert "acme/old-model isn't in Nano-GPT's list of models" in str(caught.value)
        (listing,) = server.lists
        assert listing.get_header("Authorization") is None, "the list is asked for with no key"
        with pytest.raises(ai.AIError, match="isn't in Nano-GPT's list"):
            ai.chat([], settings("acme/old-model"))
        assert len(server.lists) == 1, "it is kept a while"

    def test_or_paused(self, server):
        server.models = [{"id": "acme/model", "available": False}]
        server.answer = lambda body: (404, "not found")
        with pytest.raises(ai.AIError, match="isn't available now"):
            ai.chat([], settings("acme/model"))

    @pytest.mark.parametrize("model", [
        "anthropic/claude-sonnet-5", "sonnet", "acme/model:thinking"])
    def test_one_that_is_there_isnt(self, server, model):
        server.models = [{"id": "anthropic/claude-sonnet-5", "aliases": ["sonnet"]},
                         {"id": "acme/model"}]
        server.answer = lambda body: (400, VAGUE)
        with pytest.raises(ai.AIError) as caught:
            ai.chat([], settings(model))
        assert "list of models" not in str(caught.value) and VAGUE in str(caught.value)


    def test_isnt_looked_up_once_stopped(self, server):
        cancel = threading.Event()

        def answer(body):
            cancel.set()
            return 404, "not found"

        server.answer = answer
        with pytest.raises(ai.AIError):
            ai.chat([], settings("acme/old-model"), cancel=cancel)
        assert len(server.asked) == 1 and server.lists == []


def menu(buttons, pages=1, chapters_before=1):
    """A menu whose buttons play the chapters after the first `chapters_before`."""
    disc = menu_chapters.DiscMenu(
        pages=[menu_chapters.MenuPage(f"{n}.m2ts", False, n, JPEG) for n in range(pages)])
    for n in range(buttons):
        disc.buttons.append(menu_chapters.ChapterButton(
            n + chapters_before, n * pages // buttons, None, JPEG))
    return disc


def title(count):
    return video(duration=count * 100.0, kind="bluray", path="/lib/Glass Harbor/Disc 1") | {
        "chapters": chapters([100.0 * n for n in range(count)], count * 100.0)}


class TestALongMenu:
    @pytest.mark.parametrize("buttons, pages, limit, sizes", [
        (9, 1, 10, [10]), (10, 1, 10, [10, 2]), (24, 2, 10, None),
        (3, 1, 1, [1, 1, 1]), (3, 3, 2, [2, 2, 2]),
    ])
    def test_goes_in_requests_the_model_takes(self, buttons, pages, limit, sizes):
        disc = menu(buttons, pages)
        batches = menu_chapters._batches(disc, limit)
        counts = [menu_chapters._pictures(disc, batch, limit > 1) for batch in batches]
        assert max(counts) <= limit
        assert sorted(n for batch in batches for n in batch) == list(range(1, buttons + 1))
        if sizes:
            assert counts == sizes

    def test_its_parts_make_one_answer(self, server):
        """Eleven pictures to a model that takes ten, as it happened: a page and ten
        buttons, one of them "Play All", with a film before the songs."""
        disc, shown = menu(10), []

        def answer(body):
            sent = pictures_in(body["messages"])
            if sent > 10:
                return 400, TOO_MANY.format(sent=sent, limit=10)
            text = text_in(body["messages"])
            shown.append(text)
            numbers = [n for n in range(1, 11) if f"Button {n} plays" in text]
            reply = {"show": "Glass Harbor", "buttons": [
                {"button": n, "title": "Play All" if n == 3 else f"Song {n}",
                 "is_title": n != 3} for n in [*numbers, 99]]}
            if "Give only the buttons" not in text:
                reply["others"] = [{"chapter": 1, "title": "Opening", "confidence": "high"},
                                   {"chapter": 4, "title": "Interlude", "confidence": "low"}]
            return json.dumps(reply)

        server.answer = answer
        result = menu_chapters.ask(title(11), disc, settings())
        assert [pictures_in(body["messages"]) for body in server.asked] == [11, 10, 2]
        assert [c["title"] for c in result.chapters] == [
            "Opening", "Song 1", "Song 2", "Interlude", *[f"Song {n}" for n in range(4, 11)]]
        assert result.show == "Glass Harbor" and result.frames_sent == 11
        first, last = shown
        assert "chapter 2: Song 1" in last and "chapter 4: Play All" not in last
        assert "No song button plays chapter(s) 1, 4." in last
        assert "read already" not in first

        # Known from then on: not sent whole first.
        server.asked.clear()
        menu_chapters.ask(title(11), disc, settings())
        assert [pictures_in(body["messages"]) for body in server.asked] == [10, 2]

    def test_stop_keeps_the_next_part_from_going(self, server):
        cancel = threading.Event()
        ai._picture_limits[ai._model_key(settings())] = 10

        def answer(body):
            cancel.set()
            return '{"buttons": []}'

        server.answer = answer
        with pytest.raises(menu_chapters.Cancelled):
            menu_chapters.ask(title(11), menu(10), settings(), cancel=cancel)
        assert len(server.asked) == 1

    def test_one_that_takes_none_of_them_is_an_error_not_a_loop(self, server):
        server.answer = lambda body: (400, TOO_MANY.format(
            sent=pictures_in(body["messages"]), limit=1)
            if pictures_in(body["messages"]) > 1 else "one image maximum")
        with pytest.raises(ai.AIError, match="one image maximum"):
            menu_chapters.ask(title(11), menu(10), settings())
        assert len(server.asked) == 2


def read_off(body):
    """What a model reads off the buttons it was sent."""
    text = text_in(body["messages"])
    return json.dumps({"buttons": [
        {"button": n, "title": f"Song {n}", "is_title": True}
        for n in range(1, 30) if f"Button {n} plays" in text]})


class TestIdentifyLibrary:
    """A whole run over one disc, with the real requests: how many are made, and Stop."""

    def run(self, buttons=4, budget=40, cancel=None):
        disc = title(buttons + 1)
        services = autoname.Services()
        services.read_menu = lambda vid, cancel: menu(buttons)
        outcomes = []
        left = autoname.run(
            [("v", disc)], autoname.Options(methods={autoname.MENU}, ai_budget=budget),
            settings(), services, cancel=cancel, on_outcome=outcomes.append)
        return left, outcomes

    @pytest.fixture
    def one_at_a_time(self, server):
        ai._picture_limits[ai._model_key(settings())] = 1
        server.answer = read_off
        return server

    def test_each_part_of_a_menu_is_one_of_the_requests_it_may_make(self, one_at_a_time):
        budget, (outcome,) = self.run()
        assert len(one_at_a_time.asked) == 4
        assert (budget.used, budget.remaining, outcome.ai_used) == (4, 36, 4)
        assert "AI requests made: 4." in outcome.report_text()
        assert [c["title"] for c in outcome.change.chapters[1:]] == [
            "Song 1", "Song 2", "Song 3", "Song 4"]

    def test_a_menu_that_needs_more_than_are_left_isnt_begun(self, one_at_a_time):
        budget, (outcome,) = self.run(budget=1)
        assert one_at_a_time.asked == [] and budget.used == 0
        assert outcome.change is None
        assert "takes 4 requests" in outcome.log[0] and "1 left" in outcome.log[0]

    def test_one_refused_for_its_pictures_counts_too(self, server):
        server.answer = lambda body: read_off(body) if pictures_in(body["messages"]) <= 3 else (
            400, TOO_MANY.format(sent=5, limit=3))
        budget, (outcome,) = self.run(budget=3)
        assert [pictures_in(body["messages"]) for body in server.asked] == [5, 3, 3]
        assert (budget.used, budget.remaining, outcome.ai_used) == (3, 0, 3)

    def test_and_one_asked_again_for_an_answer_that_couldnt_be_read(self, server):
        server.answer = lambda body: "not JSON"
        budget, (outcome,) = self.run(budget=1)
        assert len(server.asked) == 1 and budget.used == 1
        assert "used up" in outcome.log[0]
        server.asked.clear()
        budget, (outcome,) = self.run(budget=5)
        assert len(server.asked) == 2 and budget.used == 2

    def test_what_was_read_before_they_ran_out_is_kept(self, one_at_a_time):
        def answer(body):
            asked = len(one_at_a_time.asked)
            return ("not JSON" if asked == 2 else read_off(body) if asked != 3 else
                    '{"buttons": [{"button": 2, "title": "Song 2", "is_title": true}]}')

        one_at_a_time.answer = answer
        budget, (outcome,) = self.run(budget=4)
        assert len(one_at_a_time.asked) == 4 and budget.remaining == 0
        # The second button was asked for twice, so the fourth never was.
        assert [c["title"] for c in outcome.change.chapters[1:]] == [
            "Song 1", "Song 2", "Song 3", None]
        assert "ran out before all of the menu was read" in outcome.report_text()

    def test_stop_keeps_the_rest_of_a_menu_from_going(self, one_at_a_time):
        cancel = threading.Event()

        def answer(body):
            cancel.set()
            return read_off(body)

        one_at_a_time.answer = answer
        budget, outcomes = self.run(cancel=cancel)
        assert len(one_at_a_time.asked) == 1 and budget.used == 1
        assert outcomes == [], "a video stopped part way isn't changed"

    @pytest.mark.parametrize("ask", [
        lambda services, asking: services.better_queries(title(2), "", ["q"], [], settings(),
                                                         **asking),
        lambda services, asking: services.choose_release(
            title(2), "", [ai_musicbrainz.Candidate({"id": "r", "title": "Live"}, [], "It", True)],
            settings(), **asking),
        lambda services, asking: services.translate(["カゲナミ"], settings(), **asking),
        lambda services, asking: services.look(ai_chapters.Situation(
            title(2), title(2)["chapters"], ai_chapters.NAME, frames_per_chapter=0),
            settings(), **asking),
    ], ids=["better search", "choice", "translation", "look"])
    def test_every_other_step_counts_and_can_be_stopped_too(self, server, ask, monkeypatch):
        """An answer that isn't JSON is asked for again: once the budget's gone, or Stop is
        pressed, it isn't."""
        monkeypatch.setattr(frames, "cached_grab_many", lambda *a, **kw: {})
        server.answer = lambda body: "not JSON"
        budget = autoname.Budget(1)
        allowance = autoname.Allowance(budget)
        with pytest.raises(ai.OutOfRequests):
            ask(autoname.Services(), {"cancel": None, "allowance": allowance})
        assert len(server.asked) == 1 and budget.used == allowance.used == 1

        cancel = threading.Event()
        server.asked.clear()
        server.answer = lambda body: cancel.set() or "not JSON"
        with pytest.raises((ai.Stopped, frames.Cancelled)):
            ask(autoname.Services(), {"cancel": cancel,
                                      "allowance": autoname.Allowance(autoname.Budget(9))})
        assert len(server.asked) == 1


needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


def jpeg(colour, size="512x288", chroma="yuvj420p"):
    return subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={colour}:size={size}",
         "-frames:v", "1", "-pix_fmt", chroma, "-f", "image2pipe", "-c:v", "mjpeg", "-"],
        capture_output=True, check=True).stdout


def pixels(picture, cell=288):
    """(width, height, the colour in the middle of each 512x288 cell, row by row)."""
    size = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=width,height", "-of", "csv=p=0", "-"],
        input=picture, capture_output=True, check=True).stdout
    width, height = map(int, size.split(b","))
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-i", "-",
         "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
        input=picture, capture_output=True, check=True).stdout

    def at(x, y):
        red, green, blue = raw[(y * width + x) * 3:][:3]
        return "red" if red > 150 else "blue" if blue > 150 else "green" if green > 60 else "black"

    return width, height, [at(x, y) for y in range(cell // 2, height, cell)
                           for x in range(256, width, 512)]


class TestFramesForAModelWithALimit:
    @needs_ffmpeg
    def test_a_sheet_has_its_frames_in_reading_order(self):
        made = frames.sheet([jpeg("red"), jpeg("green"), jpeg("blue")], 2)
        assert pixels(made) == (1024, 576, ["red", "green", "blue", "black"])

    @needs_ffmpeg
    @pytest.mark.parametrize("pictures, cell", [
        ([("red", "512x288"), ("green", "512x384"), ("blue", "512x288")], 384),
        ([("red", "512x288"), ("green", "512x288", "yuvj444p"), ("blue", "512x288")], 288),
        ([("red", "512x384"), ("green", "384x288"), ("blue", "512x288")], 384),
    ], ids=["another shape", "another chroma", "all different"])
    def test_frames_that_arent_alike_are_all_on_it(self, pictures, cell):
        """A video whose picture changes size part way: ffmpeg began the sheet again at
        each change, and only the last frame was on it."""
        made = frames.sheet([jpeg(*picture) for picture in pictures], 2)
        assert pixels(made, cell) == (1024, 2 * cell, ["red", "green", "blue", "black"])

    @needs_ffmpeg
    def test_no_sheet_is_made_with_one_of_them_missing(self):
        assert frames.sheet([jpeg("red"), b"\xff\xd8not a picture", jpeg("blue")], 2) is None

    def situation(self, count, each=2):
        return ai_chapters.Situation(
            title(count), title(count)["chapters"], ai_chapters.NAME, frames_per_chapter=each)

    def run(self, situation, **kwargs):
        return ai_chapters.run(situation, settings(), grab=lambda vid, times, **k: {
            t: JPEG for t in times}, **kwargs)

    def test_every_frame_still_goes_on_fewer_pictures(self, server, monkeypatch):
        sheets = []
        monkeypatch.setattr(frames, "sheet",
                            lambda pictures, columns: sheets.append((len(pictures), columns))
                            or JPEG)

        def answer(body):
            sent = pictures_in(body["messages"])
            return (400, TOO_MANY.format(sent=sent, limit=10)) if sent > 10 else json.dumps(
                {"chapters": [{"chapter": 1, "title": "Lanterns"}]})

        server.answer = answer
        result = self.run(self.situation(16))
        assert [pictures_in(body["messages"]) for body in server.asked] == [32, 8]
        assert sheets == [(4, 2)] * 8 and result.frames_sent == 32
        said = text_in(server.asked[-1]["messages"])
        assert "32 frames from the video follow, on 8 pictures" in said
        assert "Picture 1 has the frames at 0:03 (3s) (chapter 1, 3s in); 0:12" in said
        assert result.chapters[0]["title"] == "Lanterns"

    def test_too_few_for_them_to_be_seen_is_said(self, server):
        server.answer = lambda body: (400, "At most 1 image(s) may be provided in one prompt.")
        with pytest.raises(ai.AIError, match="takes only 1 picture in a request, too few for 32"):
            self.run(self.situation(16))
        assert len(server.asked) == 1
