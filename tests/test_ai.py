# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""The Nano-GPT wire: settings, one request, one reply. The network is
faked at urllib."""

import io
import json
import urllib.error
from http.client import HTTPSConnection, InvalidURL

import keyring
import pytest
from keyring.backends import fail
from keyring.errors import KeyringLocked

from mediabrowser.core import ai, config, creds, netguard, outbound, privacy, private_ai, store


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


@pytest.fixture
def http(monkeypatch):
    """Records requests and answers them with whatever `reply` holds."""
    calls = []
    state = {"reply": {}, "error": None}

    def urlopen(req, timeout=None):
        calls.append(req)
        if state["error"] is not None:
            raise state["error"]
        return FakeResponse(json.dumps(state["reply"]).encode("utf-8"))

    monkeypatch.setattr(ai.urllib.request, "urlopen", urlopen)
    state["calls"] = calls
    return state


def settings(**overrides):
    base = {ai.SETTING_KEY: "key-123", ai.SETTING_MODEL: "anthropic/claude-sonnet-5"}
    base.update(overrides)
    return ai.settings_from(base)


class TestSettings:
    def test_defaults_fill_in_what_isnt_stored(self, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        s = ai.settings_from({})
        assert s[ai.SETTING_MODEL] == ai.DEFAULT_MODEL
        assert s[ai.SETTING_BASE_URL] == ai.DEFAULT_BASE_URL
        assert s[ai.SETTING_FRAMES] == ai.DEFAULT_FRAMES_PER_CHAPTER
        assert not ai.is_configured(s)

    def test_the_environment_key_wins(self, monkeypatch):
        monkeypatch.setenv(ai.API_KEY_ENV, "env-key")
        assert ai.settings_from({ai.SETTING_KEY: "stored"})[ai.SETTING_KEY] == "env-key"

    def test_frames_are_kept_sane(self, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        assert ai.settings_from({ai.SETTING_FRAMES: 99})[ai.SETTING_FRAMES] == 4
        assert ai.settings_from({ai.SETTING_FRAMES: "x"})[ai.SETTING_FRAMES] == 2
        assert ai.settings_from({ai.SETTING_BASE_URL: "https://x/v1/"})[ai.SETTING_BASE_URL] == (
            "https://x/v1"
        )

    def test_online_names_the_search_provider(self, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        s = ai.settings_from({})
        assert s[ai.SETTING_SEARCH] == "kagi"
        assert ai.model_name(s) == ai.DEFAULT_MODEL
        assert ai.model_name(s, online=True) == ai.DEFAULT_MODEL + ":online/kagi"
        s = ai.settings_from({ai.SETTING_SEARCH: "perplexity"})
        assert ai.model_name(s, online=True).endswith(":online/perplexity")
        assert ai.settings_from({ai.SETTING_SEARCH: "bing"})[ai.SETTING_SEARCH] == "kagi"
        already = ai.settings_from({ai.SETTING_MODEL: "x/y:online/linkup"})
        assert ai.model_name(already, online=True) == "x/y:online/linkup"

    def test_short_model_name(self):
        assert ai.short_model_name("anthropic/claude-opus-5.5") == "claude-opus-5.5"
        assert ai.short_model_name("anthropic/claude-sonnet-5:online/kagi") == "claude-sonnet-5"


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "LIBRARIES_DIR", tmp_path / "data" / "libraries")
    monkeypatch.setattr(config, "APP_SETTINGS_FILE", tmp_path / "data" / "settings.json")
    return tmp_path / "data"


class TestTheKeyring:
    def test_the_key_comes_from_the_keyring(self, data_dir, memory_keyring, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        ai.store_key("sk-kept")
        # With the server it was entered for beside it (the default endpoint's).
        assert memory_keyring.store == {
            ("da-media-browser", ai.KEYRING_NAME): "sk-kept",
            ("da-media-browser", ai.KEYRING_ORIGIN_NAME): "https://nano-gpt.com:443"}
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-kept"

    def test_an_empty_key_is_forgotten(self, data_dir, memory_keyring, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        ai.store_key("sk-kept")
        ai.store_key("")
        ai.store_key("")  # nothing there to forget is fine too
        assert memory_keyring.store == {}
        assert not ai.is_configured(ai.load_settings())

    def test_a_key_left_in_settings_json_isnt_used(self, data_dir, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        store.save_app_settings({ai.SETTING_KEY: "sk-plain-text"})
        assert not ai.is_configured(ai.load_settings())

    def test_the_environment_key_wins_without_asking_the_keyring(self, data_dir, monkeypatch):
        monkeypatch.setenv(ai.API_KEY_ENV, "env-key")
        monkeypatch.setattr(creds, "get_secret",
                            lambda name, unlock=False: pytest.fail("keyring asked"))
        assert ai.load_settings()[ai.SETTING_KEY] == "env-key"

    def test_a_locked_keyring_means_no_key(self, data_dir, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)

        def locked(name, unlock=False):
            raise KeyringLocked("dismissed")

        monkeypatch.setattr(creds, "get_secret", locked)
        assert not ai.is_configured(ai.load_settings())

    def test_no_keyring_is_said_in_words(self, memory_keyring):
        assert creds.backend_error() is None
        keyring.set_keyring(fail.Keyring())
        assert "GNOME Keyring" in creds.backend_error()


class TestAKeyGoesOnlyWhereItWasEntered:
    """The saved key goes only to the server (scheme, host, port) it was entered for, kept
    beside it in the keyring: an address changed to another server - by hand in
    settings.json, or in Settings answered No - sends it nowhere, and says why and how to
    put it right. A key saved before this takes its address's server, with no question.
    The key itself is never deleted. As DA Private Coder keys a server's key by host and
    port (Nov 2026)."""

    @pytest.fixture(autouse=True)
    def no_environment_key(self, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)

    def saved_for(self, address, key="sk-kept"):
        ai.store_key(key, address)

    def test_an_address_changed_by_hand_to_another_server_gets_no_key(self, data_dir, http,
                                                                     memory_keyring):
        self.saved_for(ai.DEFAULT_BASE_URL)
        store.save_app_settings({ai.SETTING_BASE_URL: "https://models.example/v1",
                                 privacy.AI: True})
        settings = ai.load_settings()
        assert settings[ai.SETTING_KEY] == "" and not ai.is_configured(settings)
        said = ai.not_ready(settings)
        assert said == ("The saved Nano-GPT API key was entered for https://nano-gpt.com, not "
                        "https://models.example, so it isn't sent there. To use it with "
                        "https://models.example, open Settings → AI and save, answering "
                        "Yes when asked (Ask again… there, if you said No); or paste the key "
                        "for https://models.example there.")
        with pytest.raises(ai.NotConfigured, match="entered for https://nano-gpt.com"):
            ai.chat([{"role": "user", "content": "Glass Harbor"}], settings)
        assert http["calls"] == [], "nothing sent"
        assert ai.stored_key() == "sk-kept", "never deleted"

    @pytest.mark.parametrize("address", ["https://nano-gpt.com:8443/api/v1",
                                         "http://nano-gpt.com/api/v1",
                                         "https://api.nano-gpt.com/api/v1",
                                         "http://localhost:11434/v1"])
    def test_another_port_scheme_or_host_is_another_server(self, data_dir, address):
        self.saved_for(ai.DEFAULT_BASE_URL)
        store.save_app_settings({ai.SETTING_BASE_URL: address, privacy.AI: True})
        assert ai.load_settings()[ai.SETTING_KEY] == ""

    def test_another_path_on_the_same_server_takes_it(self, data_dir, http):
        self.saved_for(ai.DEFAULT_BASE_URL)
        store.save_app_settings({ai.SETTING_BASE_URL: "https://NANO-GPT.com:443/api/v2",
                                 privacy.AI: True})
        http["reply"] = {"choices": [{"message": {"content": "OK"}}]}
        ai.ping(ai.load_settings())
        (request,) = http["calls"]
        assert request.get_header("Authorization") == "Bearer sk-kept"

    def test_a_key_saved_beside_an_address_goes_there(self, data_dir, http):
        self.saved_for("http://192.168.1.5:8080/v1")
        # Plain http to another machine: sent once confirmed for it (Settings asks).
        store.save_app_settings({ai.SETTING_BASE_URL: "http://192.168.1.5:8080/v1",
                                 ai.SETTING_KEY_IN_CLEAR: "http://192.168.1.5:8080",
                                 privacy.AI: True})
        http["reply"] = {"choices": [{"message": {"content": "OK"}}]}
        ai.ping(ai.load_settings())
        assert http["calls"][0].get_header("Authorization") == "Bearer sk-kept"
        # Kept as that endpoint's ("Other"), it is never Nano-GPT's: the address put to
        # Nano-GPT's own has no key of its own yet, and is sent none.
        store.save_app_settings({ai.SETTING_BASE_URL: ai.DEFAULT_BASE_URL,
                                 privacy.AI: True})
        settings = ai.load_settings()
        assert settings[ai.SETTING_KEY] == ""
        assert ai.not_ready(settings) == "Set a Nano-GPT API key in Settings → AI."

    def test_a_key_saved_before_takes_its_addresss_server_with_no_question(
            self, data_dir, memory_keyring):
        memory_keyring.store[("da-media-browser", ai.KEYRING_NAME)] = "sk-old"
        store.save_app_settings({ai.SETTING_BASE_URL: "http://192.168.1.5:8080/v1"})
        # Its server taken with no question; over plain http to another machine, it is
        # held back all the same until confirmed (nothing is grandfathered, Nov 14 2026).
        held = ai.load_settings()
        assert held[ai.SETTING_KEY] == "" and held[ai.KEY_IN_CLEAR_HELD]
        assert memory_keyring.store[("da-media-browser", ai.KEYRING_ORIGIN_NAME)] == \
            "http://192.168.1.5:8080"
        store.save_app_settings({ai.SETTING_BASE_URL: "http://192.168.1.5:8080/v1",
                                 ai.SETTING_KEY_IN_CLEAR: "http://192.168.1.5:8080"})
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-old"
        # And from then on, only there.
        store.save_app_settings({ai.SETTING_BASE_URL: ai.DEFAULT_BASE_URL})
        assert ai.load_settings()[ai.SETTING_KEY] == ""
        assert memory_keyring.store[("da-media-browser", ai.KEYRING_NAME)] == "sk-old"

    def test_with_no_settings_a_key_saved_before_is_the_default_endpoints(
            self, data_dir, memory_keyring):
        memory_keyring.store[("da-media-browser", ai.KEYRING_NAME)] = "sk-old"
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-old"
        assert memory_keyring.store[("da-media-browser", ai.KEYRING_ORIGIN_NAME)] == \
            "https://nano-gpt.com:443"

    def test_a_key_whose_server_the_keyring_cant_say_is_sent_nowhere(self, data_dir,
                                                                    monkeypatch):
        self.saved_for(ai.DEFAULT_BASE_URL)
        real = creds.get_secret

        def origin_locked(name, unlock=False):
            if name == ai.KEYRING_ORIGIN_NAME:
                raise KeyringLocked("dismissed")
            return real(name, unlock)

        monkeypatch.setattr(creds, "get_secret", origin_locked)
        settings = ai.load_settings()
        assert settings[ai.SETTING_KEY] == ""
        assert "keyring didn't say which server" in ai.not_ready(settings)

    def test_the_environments_key_goes_to_nano_gpts_own_server_alone(self, data_dir,
                                                                       monkeypatch):
        """NANOGPT_API_KEY is Nano-GPT's: bound to https://nano-gpt.com, never sent to
        another endpoint the settings name (the DA apps' security standard, Nov 2026).
        It went wherever the endpoint pointed."""
        monkeypatch.setenv(ai.API_KEY_ENV, "env-key")
        store.save_app_settings({ai.SETTING_BASE_URL: "https://models.example/v1"})
        settings = ai.load_settings()
        assert settings[ai.SETTING_KEY] == ""
        assert ai.not_ready(settings).startswith(
            f"The key in {ai.API_KEY_ENV} is Nano-GPT's, and goes only to "
            "https://nano-gpt.com, not https://models.example")
        # There, the key saved for that server is sent, as ever.
        self.saved_for("https://models.example/v1")
        assert ai.load_settings()[ai.SETTING_KEY] == "sk-kept"
        # And at Nano-GPT's own, the environment's, the saved key unasked.
        store.save_app_settings({ai.SETTING_BASE_URL: "https://NANO-GPT.com:443/api/v1"})
        assert ai.load_settings()[ai.SETTING_KEY] == "env-key"

    def test_privacy_modes_tee_check_gets_no_key_for_another_server(self, data_dir,
                                                                    monkeypatch):
        self.saved_for(ai.DEFAULT_BASE_URL)
        store.save_app_settings({ai.SETTING_BASE_URL: "https://relay.example/api/v1",
                                 privacy.AI: True, ai.SETTING_PRIVACY_MODE: True,
                                 ai.SETTING_PRIVATE_MODEL: "TEE/glm-5.3-flash"})
        monkeypatch.setattr(ai, "privacy_problems", lambda *a, **k: [])
        settings = ai.load_settings()
        with pytest.raises(ai.Refused, match="entered for https://nano-gpt.com, not "
                                             "https://relay.example"):
            ai.check_attestation(settings)
        assert ai.session_of(settings).api_key == ""

    def test_an_origin_is_scheme_host_and_port(self):
        assert ai.origin_of("https://Nano-GPT.com/api/v1") == "https://nano-gpt.com:443"
        assert ai.origin_of("http://[::1]:8080/v1") == "http://[::1]:8080"
        assert ai.origin_of("http://nas.local/v1") == "http://nas.local:80"
        assert ai.origin_of("https://host:99999/") == ""
        assert ai.origin_of("nano-gpt.com/api/v1") == ""
        assert ai.shown_origin("https://nano-gpt.com:443") == "https://nano-gpt.com"
        assert ai.shown_origin("http://nas.local:8080") == "http://nas.local:8080"


class TestChat:
    def test_sends_the_openai_shape_with_the_key(self, http):
        http["reply"] = {"choices": [{"message": {"content": '{"ok": true}'}}]}
        text = ai.chat([{"role": "user", "content": "hi"}], settings())
        assert text == '{"ok": true}'
        req = http["calls"][0]
        assert req.full_url == f"{ai.DEFAULT_BASE_URL}/chat/completions"
        assert req.get_header("Authorization") == "Bearer key-123"
        body = json.loads(req.data)
        assert body["model"] == "anthropic/claude-sonnet-5"
        assert body["response_format"] == {"type": "json_object"}
        assert body["messages"] == [{"role": "user", "content": "hi"}]
        assert body["reasoning_effort"] == "low"

    def test_a_reply_cut_off_before_it_answered_says_so(self, http):
        http["reply"] = {"choices": [{"finish_reason": "length", "message": {"content": ""}}]}
        with pytest.raises(ai.AIError, match="ran out of room"):
            ai.chat([], settings())

    def test_without_a_key_nothing_is_sent(self, http, monkeypatch):
        monkeypatch.delenv(ai.API_KEY_ENV, raising=False)
        with pytest.raises(ai.NotConfigured):
            ai.chat([], ai.settings_from({}))
        assert http["calls"] == []

    def test_json_that_doesnt_parse_is_asked_for_once_more(self, http, monkeypatch):
        replies = iter(['{"title": "Say "Hi""}', '{"title": "Say \\"Hi\\""}'])
        sent = []

        def chat(messages, settings, **kwargs):
            sent.append(messages)
            return next(replies)

        monkeypatch.setattr(ai, "chat", chat)
        assert ai.chat_json([{"role": "user", "content": "q"}], settings()) == {"title": 'Say "Hi"'}
        assert len(sent) == 2 and "isn't valid JSON" in sent[1][-1]["content"]
        assert sent[1][-2] == {"role": "assistant", "content": '{"title": "Say "Hi""}'}

    def test_asking_again_sends_no_frames(self, monkeypatch):
        replies = iter(["not json", '{"ok": true}'])
        sent = []

        def chat(messages, settings, **kwargs):
            sent.append(messages)
            return next(replies)

        monkeypatch.setattr(ai, "chat", chat)
        messages = [{"role": "user", "content": [
            ai.text_part("look"), ai.image_part(b"\xff\xd8jpeg"), ai.text_part("name it"),
        ]}]
        assert ai.chat_json(messages, settings()) == {"ok": True}
        first, again = sent
        assert any(p["type"] == "image_url" for p in first[0]["content"])
        assert not any(p["type"] == "image_url" for p in again[0]["content"])
        assert again[0]["content"][0] == ai.text_part("look"), "the words stay"
        assert messages[0]["content"][1]["type"] == "image_url", "the original is untouched"

    def test_nothing_goes_but_over_https(self, http):
        assert ai.endpoint_problem("https://nano-gpt.com/api/v1") == ""
        assert ai.endpoint_problem("http://localhost:1234/v1") == ""
        assert ai.endpoint_problem("http://127.0.0.1:8080/v1") == ""
        assert ai.endpoint_problem("http://192.168.1.20:11434/v1") == "", "the local network"
        assert ai.endpoint_problem("http://models.onion/v1") == "", "an onion service"
        assert "https" in ai.endpoint_problem("http://models.example/v1")
        assert ai.endpoint_problem("ftp://nano-gpt.com/api/v1")
        plain = settings(**{ai.SETTING_BASE_URL: "http://models.example/v1"})
        assert "unencrypted" in ai.not_ready(plain)
        with pytest.raises(ai.AIError, match="unencrypted"):
            ai.chat([], plain)
        # Nor a model list, key or no key: the rule is the address's.
        with pytest.raises(ai.AIError, match="unencrypted"):
            ai.list_models(settings(**{ai.SETTING_BASE_URL: "http://models.example/v1",
                                       ai.SETTING_KEY: ""}))
        assert http["calls"] == [], "nothing was sent"

    def test_a_key_that_cant_be_sent_is_refused_without_quoting_it(self, http):
        pasted = settings(**{ai.SETTING_KEY: "sk-abc\u200bdef"})
        assert "Paste it again" in ai.not_ready(pasted)
        assert "sk-abc" not in ai.not_ready(pasted)
        with pytest.raises(ai.NotConfigured):
            ai.chat([], pasted)
        assert http["calls"] == []

    def test_content_parts_are_joined(self, http):
        http["reply"] = {"choices": [{"message": {"content": [
            {"type": "text", "text": "a"}, {"type": "text", "text": "b"},
        ]}}]}
        assert ai.chat([], settings()) == "ab"

    def test_an_error_in_the_body_is_raised(self, http):
        http["reply"] = {"error": {"message": "no such model"}}
        with pytest.raises(ai.AIError, match="no such model"):
            ai.chat([], settings())

    def test_http_errors_say_what_they_mean(self, http):
        http["error"] = urllib.error.HTTPError(
            "url", 402, "Payment Required", {}, io.BytesIO(b'{"error":{"message":"empty"}}')
        )
        with pytest.raises(ai.AIError, match="balance is empty: empty"):
            ai.chat([], settings())

    def test_a_refused_search_provider_is_its_own_error(self, http):
        http["error"] = urllib.error.HTTPError(
            "url", 400, "Bad Request", {}, io.BytesIO(
                b'{"error":{"message":"The selected web search provider is not compatible '
                b'with Zero Data Retention."}}'
            )
        )
        with pytest.raises(ai.SearchUnavailable):
            ai.chat([], settings(), online=True)
        with pytest.raises(ai.AIError) as caught:
            ai.chat([], settings(), online=False)
        assert not isinstance(caught.value, ai.SearchUnavailable)

    def test_network_failure_is_an_ai_error(self, http):
        http["error"] = urllib.error.URLError("name or service not known")
        with pytest.raises(ai.AIError, match="name or service"):
            ai.chat([], settings())

    def test_image_parts_are_data_urls(self):
        part = ai.image_part(b"\xff\xd8jpeg")
        assert part["type"] == "image_url"
        assert part["image_url"]["url"].startswith("data:image/jpeg;base64,")


class TestAPasswordInTheAddress:
    """A user name or password written into the endpoint's address is never sent, kept
    or shown. urllib cannot send them - such a request failed before anything went, as
    "nonnumeric port: 'Sekrit-77@nano-gpt.com'", the password quoted in the window and on
    What Was Sent - and Tinfoil's client would send them as Basic auth in place of the
    key. So such an address is refused wherever it is used, before anything is sent, in
    words that say how to put it right; Settings won't save one, and settings.json is
    written without its password. In SealedLore's spirit (0db15a2, Nov 2026)."""

    URL = "https://alice:Sekrit-77@nano-gpt.com/api/v1"

    @pytest.fixture(autouse=True)
    def transport(self, monkeypatch):
        sent = []

        def as_urllib_has_it(request, timeout):
            sent.append(request.full_url)
            # The first thing urllib does with an https address, before any connection.
            return HTTPSConnection(request.host)

        monkeypatch.setattr(netguard, "_transport", as_urllib_has_it)
        return sent

    def settings_held(self, **more):
        return ai.settings_from({privacy.AI: True, ai.SETTING_KEY: "sk-1",
                                 ai.SETTING_BASE_URL: self.URL, **more})

    def test_settings_holding_one_send_nothing_and_say_how_to_put_it_right(self, transport):
        for more in ({}, {ai.SETTING_PRIVACY_MODE: True,
                          ai.SETTING_PRIVATE_MODEL: "TEE/glm-5.3-flash"},
                     {ai.SETTING_PRIVACY_MODE: True,
                      ai.SETTING_PRIVATE_MODEL: "private/kimi-k3"}):
            with pytest.raises(ai.NotConfigured) as caught:
                ai.chat([{"role": "user", "content": "Glass Harbor"}], self.settings_held(**more))
            said = str(caught.value)
            assert "has a user name or password written into it" in said, more
            assert "take them out of the address" in said and "Settings' AI tab" in said
            assert "Sekrit-77" not in said and "alice" not in said
        with pytest.raises(ai.Refused) as caught:
            ai.check_attestation(self.settings_held(**{
                ai.SETTING_PRIVACY_MODE: True, ai.SETTING_PRIVATE_MODEL: "TEE/glm-5.3-flash"}))
        assert "Sekrit-77" not in str(caught.value)
        assert transport == [] and outbound.entries() == []

    def test_each_way_out_refuses_it_by_itself(self, transport):
        """However it is reached: the request, Privacy Mode's attestation and the
        sealed client each refuse it before anything is sent."""
        from mediabrowser.core import sealed
        with pytest.raises(ai.Refused, match="user name or password") as caught:
            ai._request(f"{self.URL}/chat/completions", "sk-1", {"model": "x"})
        assert "Sekrit-77" not in str(caught.value)
        with pytest.raises(private_ai.PrivacyError) as caught:
            private_ai.TeeClient(self.URL, "sk-1", "TEE/glm-5.3-flash").attest()
        assert "user name or password" in str(caught.value)
        assert "Sekrit-77" not in str(caught.value)
        with pytest.raises(private_ai.PrivacyError, match="user name or password") as caught:
            sealed.PrivateModeClient(self.URL, "sk-1")
        assert "Sekrit-77" not in str(caught.value)
        assert transport == []

    def test_the_settings_file_is_written_without_it(self):
        settings = store.load_app_settings()
        settings[ai.SETTING_BASE_URL] = "http://alice:Sekrit-77@192.168.1.5:8080/v1"
        store.save_app_settings(settings)
        written = config.APP_SETTINGS_FILE.read_text()
        assert "Sekrit-77" not in written
        kept = store.load_app_settings()[ai.SETTING_BASE_URL]
        assert kept == "http://alice@192.168.1.5:8080/v1"
        assert "user name or password" in ai.endpoint_problem(kept), "still said, and why"
        assert settings[ai.SETTING_BASE_URL].endswith("Sekrit-77@192.168.1.5:8080/v1"), \
            "what was given is not changed under the caller"
        for odd in ("http://[fd00::5", "https://:Sekrit-77@host/v1", ":Sekrit-77@host"):
            store.save_app_settings({ai.SETTING_BASE_URL: odd})
            assert "Sekrit-77" not in config.APP_SETTINGS_FILE.read_text(), odd

    def test_an_error_without_one_is_said_as_it_was(self):
        error = InvalidURL("nonnumeric port: 'x'")
        assert netguard.reason(error, "https://nano-gpt.com:x/v1") == "nonnumeric port: 'x'"
        assert netguard.reason(error) == "nonnumeric port: 'x'"
        assert "user name or password" in netguard.reason(error, "https://@nano-gpt.com/v1")


class TestParsingReplies:
    def test_plain_json(self):
        assert ai.parse_json_reply('{"a": 1}') == {"a": 1}

    def test_fenced_or_chatty_json_is_found(self):
        assert ai.parse_json_reply('Sure!\n```json\n{"a": 1}\n```') == {"a": 1}

    def test_not_json_is_an_error(self):
        with pytest.raises(ai.AIError):
            ai.parse_json_reply("no idea")
        with pytest.raises(ai.AIError):
            ai.parse_json_reply("[1, 2]")


class TestModels:
    def test_only_models_that_see_the_recommended_first(self, http):
        http["reply"] = {"data": [
            {"id": "openai/gpt-x", "name": "GPT X", "capabilities": {"vision": True}},
            {"id": "deepseek/chat", "capabilities": {"vision": False}},
            {"id": "anthropic/claude-haiku-4.5", "capabilities": {"vision": True}},
            {"id": "anthropic/claude-opus-5.5", "capabilities": {"vision": True}},
            {"id": "anthropic/claude-sonnet-5", "name": "Claude Sonnet 5",
             "capabilities": {"vision": True},
             "pricing": {"prompt": 2, "completion": 10}},
        ]}
        models = ai.list_models(settings())
        assert [m["id"] for m in models] == [
            "anthropic/claude-sonnet-5", "anthropic/claude-opus-5.5",
            "anthropic/claude-haiku-4.5", "openai/gpt-x",
        ]
        assert models[0]["note"] == "tested with this app - recommended"
        assert models[0]["price"] == "$2 in / $10 out per million tokens"
        assert ai.vision_known(models)
        assert http["calls"][0].full_url.endswith("/models?detailed=true")
        assert http["calls"][0].get_method() == "GET"

    def test_an_endpoint_that_doesnt_say_lists_everything(self, http):
        http["reply"] = {"data": [{"id": "llava"}, {"id": "llama3"}]}
        models = ai.list_models(settings())
        assert [m["id"] for m in models] == ["llama3", "llava"]
        assert not ai.vision_known(models)

    def test_web_search_only_where_nano_gpt_can_do_it(self):
        nano = settings()
        other = settings(**{ai.SETTING_BASE_URL: "https://api.openai.com/v1"})
        assert ai.searches_the_web(nano) and not ai.searches_the_web(other)
        assert ai.model_name(nano, online=True).endswith(":online/kagi")
        assert ai.model_name(other, online=True) == "anthropic/claude-sonnet-5"
