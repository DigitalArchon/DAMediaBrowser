# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Talking to a language model through Nano-GPT.

Nano-GPT is a pay-as-you-go gateway that speaks the OpenAI chat-completions
dialect and fronts the Claude models (among hundreds of others), which is
what lets this app send a few frames of a concert and a tracklist to a
model that can read the song caption on screen, recall a setlist, and
translate a title - without a subscription to anyone.

This module is only the wire: settings, one request, one reply. What to
ask is ai_chapters' business. The API key lives in the OS keyring (see
creds), never in settings.json; NANOGPT_API_KEY in the environment wins
over it. Nothing is sent unless Settings → Privacy allows the AI, and no
web search is asked for unless it allows that too (see privacy).

Two ways out, and every request says which it took (destination()):

- Ordinarily, over https to the endpoint on the AI tab, which can read it,
  and passes it on to whoever runs the model.
- In Privacy Mode, only to the private model set beside it, whose enclave
  is attested before anything is sent to it (private_ai): a private/ model
  sealed end to end, so that Nano-GPT relays only ciphertext (sealed.py), or
  a TEE/ model, which Nano-GPT's gateway still reads on the way. There is no
  web search then - Nano-GPT would have to read the request to run one -
  and nothing ever falls back to the ordinary model.

An operation's settings are loaded once, when it starts, and its Privacy
Mode is decided then (settings_from). What is switched off or tightened in
Settings since is still held to at every request (_tightened): a run that
began with the AI allowed sends nothing more once it isn't, and one that
began outside Privacy Mode sends nothing more to the ordinary model once
Privacy Mode is on.

Every request is listed as it is made in outbound, for Help → What Was Sent.
"""

from __future__ import annotations

import base64
import http.client
import json
import os
import re
import time
import urllib.error
import urllib.request
from urllib.parse import urlparse

from . import (
    anthropic,
    creds,
    levels,
    netguard,
    outbound,
    privacy,
    private_ai,
    safejson,
    services,
    store,
    tee_price,
)

DEFAULT_BASE_URL = "https://nano-gpt.com/api/v1"

# The providers Settings → AI offers for its one endpoint. Which one an address is, is
# read from the address itself (provider_of), however it got into the settings - chosen
# in Settings, typed by hand, an older settings.json - and with it the protocol, the
# sealing, where its key may go and the privacy it has (services.py, levels.py): when in
# doubt, sealed.
NANOGPT, CHUTES, TINFOIL, ANTHROPIC, OTHER = "nanogpt", "chutes", "tinfoil", "anthropic", "other"
PROVIDERS = {
    NANOGPT: "NanoGPT",
    CHUTES: "Chutes",
    TINFOIL: "Tinfoil",
    ANTHROPIC: "Anthropic",
    OTHER: "Other (OpenAI-compatible)",
}
# Who a key is, in a sentence ("the saved Nano-GPT API key").
KEY_NAMES = {NANOGPT: "Nano-GPT", CHUTES: "Chutes", TINFOIL: "Tinfoil",
             ANTHROPIC: "Anthropic", OTHER: "endpoint's"}
# The address each named provider's preset fills in.
PROVIDER_ADDRESSES = {
    NANOGPT: DEFAULT_BASE_URL,
    CHUTES: services.CHUTES_BASE_URL,
    TINFOIL: services.TINFOIL_BASE_URL,
    ANTHROPIC: services.ANTHROPIC_URL,
}
# The model each preset fills in: one that can see the frames. Tinfoil's and Chutes' are
# end-to-end encrypted (highest privacy and partial); Anthropic's is the model this app
# was tested with, at Anthropic itself.
PROVIDER_MODELS = {
    NANOGPT: "anthropic/claude-sonnet-5",
    CHUTES: "Qwen/Qwen3.6-27B-TEE",
    TINFOIL: "kimi-k3-1-pro",
    ANTHROPIC: "claude-sonnet-5",
}
# Where each provider's API key is kept in the keyring, one per provider, each beside
# the origin it was entered for: switching provider, and back, loses none. Nano-GPT's is
# the one entry the app has always had, so a key saved before there were providers is
# where it was; for another provider whose own is empty, it is used where it was
# entered for (key_slot).
KEY_SLOTS = {
    NANOGPT: ("nanogpt-api-key", "nanogpt-api-key-origin"),
    CHUTES: ("chutes-api-key", "chutes-api-key-origin"),
    TINFOIL: ("tinfoil-api-key", "tinfoil-api-key-origin"),
    ANTHROPIC: ("anthropic-api-key", "anthropic-api-key-origin"),
    OTHER: ("other-api-key", "other-api-key-origin"),
}
# What each protocol is called where the form says it.
PROTOCOL_WORDS = {
    "openai": "OpenAI's chat completions API",
    "anthropic": "Anthropic's Messages API",
    "tinfoil": "Tinfoil's own API, every request end-to-end encrypted (EHBP)",
}
# Nano-GPT's own server, as a key is held to it (origin_of): the only one the key in
# NANOGPT_API_KEY is sent to.
NANOGPT_ORIGIN = "https://nano-gpt.com:443"
NANO_GPT_HOST = "nano-gpt.com"
# Sonnet reads captions and knows setlists well enough, at a fraction of
# Opus's price; the model is a setting for anyone who wants to spend more.
DEFAULT_MODEL = "anthropic/claude-sonnet-5"
# Frames per chapter start sent to the model. Two catches a song caption
# that appears a few seconds in or a dozen.
DEFAULT_FRAMES_PER_CHAPTER = 2

API_KEY_ENV = "NANOGPT_API_KEY"
# The key's name in the keyring.
KEYRING_NAME = "nanogpt-api-key"
# Beside it in the keyring: the origin (scheme, host, port) of the address the key was
# entered for. A request carries the saved key only there (settings_from): an address
# changed to another server, in Settings or by hand in settings.json, never takes the key
# along unasked. In the keyring, not settings.json, so that an edit of the file alone
# can't move it either.
KEYRING_ORIGIN_NAME = "nanogpt-api-key-origin"

SETTING_KEY = "ai_api_key"
SETTING_MODEL = "ai_model"
SETTING_BASE_URL = "ai_base_url"
SETTING_FRAMES = "ai_frames_per_chapter"
SETTING_SEARCH = "ai_search"
# Privacy Mode: only the private model, attested first.
SETTING_PRIVACY_MODE = "ai_privacy_mode"
SETTING_PRIVATE_MODEL = "ai_private_model"
SETTING_STRICT = "ai_privacy_strict"
# After a TEE/ reply whose receipt holds, name the provider that ran the model, from
# RedPill's public record of its gateway's session (private_ai.TeeClient.served_by). Off
# by default: it connects to api.redpill.ai directly, not through Nano-GPT, so RedPill
# sees this computer's address (SealedLore's author, Nov 11 2026: a clear choice in
# Settings, said plainly beside it). Held to this app's rule that a run's privacy only
# ever tightens (_names_upstreams): it counts for a run only if it was on when the run
# began and is still on at the reply - off, nothing more is looked up, at once; on, from
# the next run.
SETTING_NAME_UPSTREAMS = "ai_tee_name_upstreams"
# Not settings: what settings_from adds for the operation they are loaded for.
SESSION = "_privacy_session"    # its private_ai.PrivacySession, in Privacy Mode
FROM_FORM = "_from_form"        # Settings' own form, which is newer than the file
# Given to settings_from with the saved key: the origin it was entered for (key_origin).
# Given back: why the saved key is not sent to the address in force, when it isn't.
KEY_ORIGIN = "_key_origin"
KEY_HELD = "_key_held"
# Given to settings_from by load_settings: why the keyring's key couldn't be read (it is
# locked, or asks for its password), said as KEY_HELD is when there's no key to send.
KEY_UNREAD = "_key_unread"
# Given back: the key couldn't be read because the keyring is locked (or asks for its
# password now): a button that sends to the AI asks it to unlock (key_locked).
KEY_LOCKED = "_key_locked"
# Given to settings_from with the saved key: the keyring entry it came from (KEY_SLOTS).
KEY_SLOT = "_key_slot"
# Given back: the provider the address is (provider_of).
PROVIDER = "_provider"
# Set by carry_on: the least privacy, as levels.rank counts it, that an operation begun
# more private must keep, whatever Settings say now; and the feature, for the refusal.
KEPT = "_kept_privacy"
FEATURE = "_feature"
# In settings.json: the server the user said No to sending the saved key to, when
# Settings asked (an origin, origin_of; no key in it). Save asks no more about it - a
# question asked at every Save is soon answered Yes without reading - and Settings → AI
# says the key is held back there, with Ask again…. A key entered for that server, or
# the address put back where the key was entered for, lets the No go.
SETTING_KEY_DECLINED = "ai_key_declined"
# In settings.json: the server the saved key was confirmed for going over plain http to
# another machine on the local network (netguard.in_the_clear), where anyone on it can
# read it (an origin; no key in it). Until then it is not sent there: nothing is taken as
# confirmed, a key going there before this was asked included (the author, Nov 14 2026).
# Settings asks (No the default), and shows one held back with Confirm….
SETTING_KEY_IN_CLEAR = "ai_key_in_clear"
# Given back by settings_from beside KEY_HELD: True when the key is held back for that.
KEY_IN_CLEAR_HELD = "_key_in_clear_held"

# The private model Privacy Mode starts with: end-to-end encrypted, and it can
# see the frames. Kimi K3.1 Pro, post-trained from Kimi K3, chosen by the author
# when nano-gpt retired private/kimi-k3 (Nov 11 2026); it always reasons, which
# REASONING_EFFORT keeps short. Only for settings that name no private model: a
# saved private/kimi-k3 stays as it is, refused as no longer offered
# (private_ai.ModelRetired), never swapped for this unasked.
DEFAULT_PRIVATE_MODEL = "private/kimi-k3-1-pro"

# Who runs the web search when the model is asked to look a show up, as
# Nano-GPT names them in a model's ":online/<provider>" suffix. Kagi and
# Perplexity find a setlist.fm page for a show where LinkUp (Nano-GPT's
# default) often doesn't.
SEARCH_PROVIDERS = {
    "kagi": "Kagi",
    "perplexity": "Perplexity",
    "perplexity-deep": "Perplexity (deep)",
    "linkup": "LinkUp",
    "linkup-deep": "LinkUp (deep)",
}
DEFAULT_SEARCH = "kagi"

DEFAULT_SETTINGS = {
    SETTING_KEY: "",
    SETTING_MODEL: DEFAULT_MODEL,
    SETTING_BASE_URL: DEFAULT_BASE_URL,
    SETTING_FRAMES: DEFAULT_FRAMES_PER_CHAPTER,
    SETTING_SEARCH: DEFAULT_SEARCH,
    SETTING_PRIVATE_MODEL: DEFAULT_PRIVATE_MODEL,
}

# A reply for a long concert is a few thousand tokens; this is headroom,
# not a target.
MAX_REPLY_TOKENS = 8192
# How hard the model may think before answering. Claude models on Nano-GPT
# think by default, and on a confusing request one spent all 8,192 of its
# tokens thinking - 90 seconds and 8 cents for no answer. "low" still
# thinks a little; reading and naming don't need more.
REASONING_EFFORT = "low"
# Sending forty images and waiting on a big model can take a while.
TIMEOUT_SECONDS = 240


class AIError(Exception):
    # The HTTP status it was refused with, where it was.
    status: int | None = None


class NotConfigured(AIError):
    """No API key: nothing can be asked until one is set."""


class Refused(AIError):
    """Nothing was sent: the address, the key or a check said no."""


class TooManyPictures(AIError):
    """The model takes no more than `limit` pictures in a request, and this one had
    more. Nothing was read, and nothing is charged for it."""

    def __init__(self, message: str, limit: int) -> None:
        super().__init__(message)
        self.limit = limit


class SearchUnavailable(AIError):
    """The chosen web search provider is refused for this account: Nano-GPT
    allows only LinkUp when Zero Data Retention is switched on."""


class Stopped(AIError):
    """Stop was pressed while the request was being got ready (its enclave
    attested, above all): it was never sent. Or while its answer was on its way:
    nothing more is asked."""


class OutOfRequests(AIError):
    """The run this is for has made as many requests as it may (`allowance`): this one
    was never sent."""


# What Was Sent's word for a request Stop kept from going.
STOPPED = outbound.STOPPED_BEFORE


def _unless_stopped(cancel, service: str, url: str, what: str, protection: str,
                    text: str) -> None:
    """Stop, pressed while this request was being got ready - Privacy Mode attests
    its enclave first, which takes seconds - stops it here, the last moment before
    it would go: nothing of it is sent, and What Was Sent says so. Until 2026-11-29
    a Stop pressed then said "nothing was applied" in Detect Chapters, and the frames
    and the prompt went all the same once the attestation was done."""
    if cancel is not None and cancel.is_set():
        outbound.record(service, url, what, protection, "Not sent",
                        outbound.STOPPED_UNSENT, STOPPED, text)
        raise Stopped(STOPPED)


def _may_go(settings: dict | None, cancel, allowance, service: str, url: str, what: str,
            protection: str, text: str) -> None:
    """The last look before any request goes to a model, the first time or again: Stop
    (_unless_stopped); what Settings allows now (_tightened), which may have changed while
    an enclave was attested or an earlier request was out; and the run's allowance, which
    this request comes out of."""
    _unless_stopped(cancel, service, url, what, protection, text)
    held = _tightened(settings) if settings is not None else ""
    if held:
        raise NotConfigured(held)
    if allowance is not None:
        allowance.spend()


def key_in_clear_held(address: str) -> str:
    """Why the saved key is not sent to `address`: plain http to another machine, not
    confirmed for it (SETTING_KEY_IN_CLEAR)."""
    return (f"The Nano-GPT API key would go over plain http, unencrypted, to "
            f"{shown_origin(origin_of(address))}, another machine on your network, where "
            f"anyone on it can read it, so it is not sent until you confirm that once: in "
            f"Settings → AI, Confirm… beside it; or use the server's https:// address.")


def settings_from(app_settings: dict, form: bool = False) -> dict:
    """The AI settings in force: the stored ones over the defaults, with
    the environment's key over the stored one.

    In Privacy Mode, with the AI allowed, the operation these are loaded
    for gets its PrivacySession here, under SESSION: its private model and
    strictness are fixed from this moment. `form` is for Settings' own
    form, whose choices are newer than settings.json's (see _tightened)."""
    settings = dict(DEFAULT_SETTINGS)
    for key in DEFAULT_SETTINGS:
        if app_settings.get(key) not in (None, ""):
            settings[key] = app_settings[key]
    settings[SETTING_BASE_URL] = str(settings[SETTING_BASE_URL]).rstrip("/")
    # The environment's key is Nano-GPT's, and goes to Nano-GPT's own server alone
    # (NANOGPT_ORIGIN), never to another endpoint the settings name: there the saved key,
    # if it was entered for it, is used instead (the DA apps' security standard, Nov
    # 2026). It used to go wherever the endpoint pointed.
    env_key = os.environ.get(API_KEY_ENV, "").strip()
    on_nanogpt = origin_of(settings[SETTING_BASE_URL]) == NANOGPT_ORIGIN
    if env_key and on_nanogpt:
        settings[SETTING_KEY] = env_key
    # The saved key goes only to the server it was entered for (KEYRING_ORIGIN_NAME): to
    # another, it is not sent, and not_ready says why.
    settings[KEY_HELD] = ""
    address = settings[SETTING_BASE_URL]
    settings[PROVIDER] = provider_of(address)
    settings[KEY_SLOT] = app_settings.get(KEY_SLOT) or settings[PROVIDER]
    entered_for = app_settings.get(KEY_ORIGIN)
    if not (env_key and on_nanogpt) and settings[SETTING_KEY] and entered_for is not None \
            and not key_goes(entered_for, address):
        settings[KEY_HELD] = key_held(entered_for, address, settings[KEY_SLOT])
        settings[SETTING_KEY] = ""
    # Where the key in force was entered for, for the clients that hold it to that
    # themselves (Tinfoil's, Chutes'): a key typed beside the address is the address's.
    settings[KEY_ORIGIN] = entered_for if entered_for is not None else origin_of(address)
    if env_key and not on_nanogpt and not settings[SETTING_KEY] and not settings[KEY_HELD]:
        settings[KEY_HELD] = env_key_held(settings[SETTING_BASE_URL])
    if not settings[SETTING_KEY] and not settings[KEY_HELD] and app_settings.get(KEY_UNREAD):
        settings[KEY_HELD] = app_settings[KEY_UNREAD]
    settings[KEY_LOCKED] = bool(app_settings.get(KEY_LOCKED)) and not settings[SETTING_KEY]
    # Over plain http to another machine: only once confirmed for that server.
    settings[KEY_IN_CLEAR_HELD] = False
    address = settings[SETTING_BASE_URL]
    if settings[SETTING_KEY] and netguard.in_the_clear(address) \
            and app_settings.get(SETTING_KEY_IN_CLEAR) != origin_of(address):
        settings[KEY_HELD] = key_in_clear_held(address)
        settings[KEY_IN_CLEAR_HELD] = True
        settings[SETTING_KEY] = ""
    try:
        settings[SETTING_FRAMES] = max(1, min(4, int(settings[SETTING_FRAMES])))
    except (TypeError, ValueError):
        settings[SETTING_FRAMES] = DEFAULT_FRAMES_PER_CHAPTER
    if settings[SETTING_SEARCH] not in SEARCH_PROVIDERS:
        settings[SETTING_SEARCH] = DEFAULT_SEARCH
    for choice in (privacy.AI, privacy.WEB_SEARCH):
        settings[choice] = privacy.allowed(choice, app_settings)
    settings[SETTING_PRIVATE_MODEL] = str(settings[SETTING_PRIVATE_MODEL]).strip()
    settings[SETTING_PRIVACY_MODE] = _on(app_settings.get(SETTING_PRIVACY_MODE))
    settings[SETTING_STRICT] = _on(app_settings.get(SETTING_STRICT))
    # Unlike Privacy Mode and Strict, which only tighten, this one sends something more,
    # to RedPill: on only when plainly on.
    settings[SETTING_NAME_UPSTREAMS] = app_settings.get(SETTING_NAME_UPSTREAMS) is True
    settings[FROM_FORM] = form
    if settings[privacy.AI] and settings[SETTING_PRIVACY_MODE]:
        settings[SESSION] = _session(settings)
    elif settings[privacy.AI] and sealed_ordinary(settings):
        # Tinfoil's every model, and Chutes' -TEE ones, go only sealed, Privacy Mode or
        # not: the ordinary model there has a session of its own, attested first.
        settings[SESSION] = _session(settings, settings[SETTING_MODEL])
    return settings


def sealed_ordinary(settings: dict) -> bool:
    """Whether the ordinary model is one only ever sent sealed at its endpoint - any
    model on Tinfoil's API, a -TEE model on Chutes' - so that it goes through a session
    of its own, as a private model does. (A private/ one on Nano-GPT is still Privacy
    Mode's alone: _sealed_only_message.)"""
    found = levels.privacy_at(settings.get(SETTING_MODEL), settings.get(SETTING_BASE_URL))
    return found.sealed and found.service in (levels.TINFOIL, levels.CHUTES)


def _on(value) -> bool:
    """A switch as settings.json has it. Privacy Mode and Strict only ever
    tighten, so a value that is neither true nor false - edited by hand, or
    damaged - reads as on: off, the next request would have gone to the
    ordinary model."""
    if isinstance(value, bool) or value is None:
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in ("false", "0", "no", "off", ""):
        return False
    return value != 0


def _session(settings: dict, model: str | None = None,
             keyless: bool = False) -> private_ai.PrivacySession:
    """The operation's session for `model` (the private model unless another is given)
    at the endpoint: its kind and its sealed client by the address and the model
    (levels.privacy_at) - nano-gpt's relay for a private/ model, Tinfoil's own API for
    every model there, Chutes' end-to-end encryption for a -TEE model on Chutes.
    `keyless`: for Check Attestation without a key, which attests what can be attested
    without one and seals nothing."""
    url = settings[SETTING_BASE_URL]
    model = settings[SETTING_PRIVATE_MODEL] if model is None else model
    found = levels.privacy_at(model, url)
    kind = private_ai.E2EE if found.sealed else private_ai.TEE if found.kind == "tee" else None
    saved_for = settings.get(KEY_ORIGIN) or ""
    factory = None
    if found.service == levels.TINFOIL:
        def factory(api_url, api_key, timeout):
            from . import tinfoil_direct
            if keyless:
                return _KeylessTinfoil(api_url)
            return tinfoil_direct.TinfoilDirectClient(api_url, api_key, key_saved_for=saved_for,
                                                      request_timeout=timeout)
    elif found.service == levels.CHUTES:
        def factory(api_url, api_key, timeout):
            from . import chutes
            client = (_KeylessChutes if keyless else chutes.ChutesClient)(
                api_url, api_key, key_saved_for=saved_for, request_timeout=timeout,
                state=_chutes_state())
            return client
    session = private_ai.PrivacySession(
        url, settings[SETTING_KEY], model,
        request_timeout=TIMEOUT_SECONDS, strict=settings[SETTING_STRICT],
        tee_factory=_tee_client, sealed_factory=factory, kind=kind, service=found.service,
    )
    session.listener = _attestation_listener(session)
    return session


_chutes_shared = None


def _chutes_state():
    """What Chutes' clients share across operations, as SealedLore's do: its lists and
    its instances' attestations, each good for its time (chutes.REATTEST_SECONDS), so that
    an operation started a minute after another does not spend Chutes' 60 evidence calls
    a minute, shared by all its users, again. Its nonces are each used once whatever."""
    global _chutes_shared
    if _chutes_shared is None:
        from . import chutes
        _chutes_shared = chutes.ChutesState()
    return _chutes_shared


class _KeylessTinfoil:
    """Check Attestation of Tinfoil's router without a key: attested from its own V3
    document as every request's is (tinfoil_direct.v3_verify), and the keyless listing
    read; nothing is ever sealed to it, and it sends nothing else."""

    def __init__(self, api_url):
        from . import sealed, tinfoil_direct
        ok, message = sealed.available()
        if not ok:
            raise private_ai.PrivacyError(message or sealed.INSTALL_HINT)
        insecure = netguard.problem(tinfoil_direct.base_of(api_url))
        if insecure:
            raise private_ai.PrivacyError(insecure)
        self.base = tinfoil_direct.base_of(api_url)
        host = services.host_of(self.base)
        self.enclave = sealed.Enclave(
            tinfoil_direct.origin_of(self.base),
            verifier=lambda origin, secret: tinfoil_direct.within(
                tinfoil_direct.ATTEMPT_SECONDS,
                lambda: tinfoil_direct.v3_verify(host, origin, secret)))
        self.listing = tinfoil_direct.Listing(self.base)
        self.reattested = None

    def check_offered(self, model):
        entries = self.listing.known()
        if entries is not None and model not in entries:
            raise private_ai.ModelRetired(model, sorted(entries), service="Tinfoil")

    def attest(self, model):
        from . import tinfoil_direct
        return tinfoil_direct.v3_record(model, self.enclave.current())

    def accept(self, attestation):
        pass


def _keyless_chutes():
    from . import chutes

    class KeylessChutes(chutes.ChutesClient):
        """Check Attestation of a Chutes -TEE model without a key: Chutes' public evidence
        for the whole chute, checked as far as it can be without the key
        (ChutesClient.attest_public: the key binding unchecked). Nothing is sealed to what
        it found."""

        def attest(self, model):
            refused = chutes.mlkem_refusal()
            if refused:
                raise private_ai.PrivacyError(refused)
            return self.attest_public(model)

    return KeylessChutes


def _KeylessChutes(*args, **kwargs):  # noqa: N802 - stands for the class it makes
    return _keyless_chutes()(*args, **kwargs)


def _tee_client(api_url, api_key, model) -> private_ai.TeeClient:
    """A TEE/ model's client, its requests through netguard as ever, and the one of
    them that goes somewhere of its own listed on What Was Sent (_ListedLookups)."""
    return private_ai.TeeClient(api_url, api_key, model, session=_ListedLookups())


class _ListedLookups(netguard.Session):
    """netguard's Session for a TEE/ model's checks, which lists on What Was Sent the
    one request among them that goes to a service of its own: RedPill's record of a
    reply's session, from api.redpill.ai (Settings → Privacy, "Name the provider behind
    each TEE reply"). The attestations, Intel's and NVIDIA's included, are listed once
    each by the session's listener."""

    WHAT = ("a TEE reply's session id, to name the provider that ran the model: nothing "
            "about your videos, and no key")
    HOW = ("Asked RedPill's api.redpill.ai directly, not through Nano-GPT: it sees this "
           "computer's internet address, or the proxy's")

    def __init__(self):
        # TeeClient's own: its public fetches follow a redirect where netguard allows,
        # and nano-gpt's, with the key, none (TeeClient._get).
        super().__init__(follow=True)

    def request(self, method, url, *args, **kwargs):
        if not str(url).startswith(private_ai.SESSION_RECORDS):
            return super().request(method, url, *args, **kwargs)
        entry = outbound.begin("RedPill", url, self.WHAT, outbound.CLEAR, self.HOW)
        try:
            response = super().request(method, url, *args, **kwargs)
        except netguard.RequestError as exc:
            refused = isinstance(exc.__cause__, netguard.REFUSALS)
            outbound.finish(entry, outbound.REFUSED if refused else outbound.FAILED, str(exc))
            raise
        except Exception as exc:  # listed, then on as before
            outbound.finish(entry, outbound.FAILED, f"{type(exc).__name__}: {exc}")
            raise
        outbound.finish(entry, outbound.SENT, f"HTTP {response.status_code}")
        return response


def _names_upstreams(settings: dict) -> bool:
    """Whether a TEE/ reply's provider is named now (SETTING_NAME_UPSTREAMS), held to
    this app's rule that a run's privacy only ever tightens: only if it was on when the
    run began (`settings`, loaded then) and is still on in settings.json at this reply.
    Switched off, the lookups stop at once, in a run already going too; switched on,
    they begin with the next run, never part way through one already going. (SealedLore
    and DA Assistant read it at each reply alone.) Settings' own form goes by what it
    shows."""
    if not settings.get(SETTING_NAME_UPSTREAMS):
        return False
    if settings.get(FROM_FORM):
        return True
    return store.load_app_settings().get(SETTING_NAME_UPSTREAMS) is True


def load_settings(app_settings: dict | None = None, unlock: bool = False) -> dict:
    """The AI settings in force: settings.json's (or the app's settings
    given, already loaded), with the key from the keyring, for the server it
    was entered for (key_origin). A keyring that can't be reached, or stays
    locked, just means no key - the environment's, if it has one, doesn't
    need it - and a locked one is said as the reason (KEY_UNREAD, KEY_LOCKED).
    It is asked to unlock (`unlock`) only for something the user did that needs
    the key: a button that sends to the AI, never a window opening (creds). With
    the AI switched off in Settings → Privacy, the keyring isn't asked at all."""
    app_settings = store.load_app_settings() if app_settings is None else dict(app_settings)
    address = str(app_settings.get(SETTING_BASE_URL) or DEFAULT_BASE_URL).rstrip("/")
    if not privacy.allowed(privacy.AI, app_settings):
        app_settings[SETTING_KEY] = ""      # nothing is sent: nothing is read either
    elif os.environ.get(API_KEY_ENV, "").strip() and origin_of(address) == NANOGPT_ORIGIN:
        app_settings[SETTING_KEY] = ""      # the environment's stands, the keyring unasked
    else:
        # Another endpoint than Nano-GPT's is never sent the environment's key
        # (settings_from): the saved key, if it was entered for it.
        slot = key_slot(address, unlock)
        app_settings[KEY_SLOT] = slot
        app_settings[SETTING_KEY], app_settings[KEY_UNREAD] = _read_key(slot, unlock)
        app_settings[KEY_LOCKED] = bool(app_settings[KEY_UNREAD])
        if app_settings[SETTING_KEY]:
            app_settings[KEY_ORIGIN] = key_origin(app_settings.get(SETTING_BASE_URL), slot, unlock)
    return settings_from(app_settings)


def _read_key(slot: str, unlock: bool = False) -> tuple[str, str]:
    """(the key kept for one provider, or ""; why it couldn't be read, when the
    keyring is locked or asks for its password, else "")."""
    try:
        return creds.get_secret(KEY_SLOTS.get(slot, KEY_SLOTS[NANOGPT])[0], unlock) or "", ""
    except (creds.Locked, creds.NotAnswering) as e:
        return "", str(e)
    except Exception:  # noqa: BLE001 - no keyring at all: no key
        return "", ""


def stored_key(slot: str = NANOGPT, unlock: bool = False) -> str:
    """The key kept for one provider (KEY_SLOTS), or "" for none. A locked
    keyring is asked to unlock only with `unlock` (creds)."""
    return _read_key(slot, unlock)[0]


def store_key(key: str, address: str = DEFAULT_BASE_URL, slot: str | None = None) -> None:
    """Keep the key in the keyring, for the server of `address` - the one it
    was entered for, and the only one it is sent to (KEYRING_ORIGIN_NAME) - in the
    entry of the provider that address is (provider_of), or of `slot`; or forget that
    entry's when empty. Raises when the keyring can't be written."""
    name, origin = KEY_SLOTS[slot or provider_of(address or DEFAULT_BASE_URL)]
    # Settings' Save: the user's own, so a locked keyring is asked to unlock
    if key:
        creds.set_secret(name, key, unlock=True)
        creds.set_secret(origin, origin_of(address or DEFAULT_BASE_URL), unlock=True)
    else:
        creds.delete_secret(name, unlock=True)
        creds.delete_secret(origin, unlock=True)


def let_key_go_to(address: str, slot: str = NANOGPT) -> None:
    """Send the saved key to the server of `address` from now on, in place of the one
    it was entered for: the user said yes to it (Settings). The key itself is left as
    it is. Raises when the keyring can't be written."""
    creds.set_secret(KEY_SLOTS[slot][1], origin_of(address), unlock=True)


# --- the provider, read from the address ---------------------------------------


def provider_of(address) -> str:
    """Which provider an address is - TINFOIL, CHUTES, ANTHROPIC, NANOGPT, or OTHER -
    read from the address alone, however it got into the settings: Tinfoil's host is
    Tinfoil's whatever else is said (services.service_of)."""
    found = services.service_of(address)
    if found:
        return found
    if services.under(services.host_of(address), NANO_GPT_HOST):
        return NANOGPT
    return OTHER


def protocol_of(address) -> str:
    """The protocol the endpoint at `address` speaks, read from it alone: "tinfoil"
    (sealed) for Tinfoil's host, "anthropic" for Anthropic's API and Chutes' proxy of
    it (claude.chutes.ai), "openai" for the rest. Not a setting: an older settings.json
    or an address typed by hand can never pair Tinfoil's host with a plain protocol."""
    return services.chat_protocol(address)


def key_goes(entered_for: str, address) -> bool:
    """Whether a key entered for the origin `entered_for` goes to `address`: the same
    origin, or - the one stated exception - from one of Chutes' three fixed origins to
    another (services.CHUTES_KEY_ORIGINS)."""
    there = origin_of(address)
    if entered_for == there:
        return True
    return entered_for in services.CHUTES_KEY_ORIGINS and there in services.CHUTES_KEY_ORIGINS


def key_slot(address, unlock: bool = False) -> str:
    """The keyring entry whose key goes with `address`: its provider's own, or - while
    that is empty - Nano-GPT's, the one entry the app had before there were providers:
    for another endpoint ("Other") always, as before, so that its origin rule holds it
    back from a server it was not entered for and Settings can ask (Ask again…); for
    Chutes, Tinfoil or Anthropic only where that key was entered for this address (a
    key saved for one of them before keeps working there; a Nano-GPT key is never
    offered to them)."""
    provider = provider_of(address)
    if provider == NANOGPT or stored_key(provider, unlock) or not stored_key(NANOGPT, unlock):
        return provider
    if provider == OTHER:
        return NANOGPT
    try:
        legacy = creds.get_secret(KEY_SLOTS[NANOGPT][1], unlock) or ""
    except Exception:  # noqa: BLE001 - keyring locked or unavailable
        legacy = ""
    return NANOGPT if legacy and key_goes(legacy, address) else provider


def origin_of(address) -> str:
    """The server an address names, as a key is held to it: "scheme://host:port", in
    lower case, the scheme's own port written out; "" for one that can't be read."""
    try:
        parsed = urlparse(str(address or "").strip())
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").lower()
        port = parsed.port or {"https": 443, "http": 80}.get(scheme)
    except ValueError:
        return ""
    if not scheme or not host or port is None:
        return ""
    return f"{scheme}://{f'[{host}]' if ':' in host else host}:{port}"


def shown_origin(origin: str) -> str:
    """An origin (origin_of) as it is said: its port only when it isn't the scheme's own."""
    for scheme, port in (("https", 443), ("http", 80)):
        if origin.startswith(f"{scheme}://") and origin.endswith(f":{port}"):
            return origin[:-len(f":{port}")]
    return origin


def key_origin(address=None, slot: str = NANOGPT, unlock: bool = False) -> str:
    """The server the saved key was entered for (KEYRING_ORIGIN_NAME, or `slot`'s). A key
    saved by a version that kept none takes the server of the address saved beside it
    (`address`, settings.json's, else the default), once and with no question, and is
    kept so from then on. "" when the keyring can't say (locked, or gone since the key
    was read): a key whose server isn't known is sent nowhere."""
    entry = KEY_SLOTS[slot][1]
    try:
        origin = creds.get_secret(entry, unlock)
    except Exception:  # noqa: BLE001 - keyring locked or unavailable
        return ""
    if origin:
        return origin
    origin = origin_of(address or DEFAULT_BASE_URL)
    try:
        creds.set_secret(entry, origin, unlock)
    except Exception:  # noqa: BLE001 - kept next time; the address stands for now
        pass
    return origin


def env_key_held(address: str) -> str:
    """Why the environment's key is not sent to `address`: it is Nano-GPT's own."""
    there = shown_origin(origin_of(address)) or netguard.shown(address)
    return (f"The key in {API_KEY_ENV} is Nano-GPT's, and goes only to "
            f"{shown_origin(NANOGPT_ORIGIN)}, not {there}. Paste the key for {there} in "
            f"Settings → AI.")


def key_held(entered_for: str, address: str, slot: str = NANOGPT) -> str:
    """Why the saved key is not sent to `address`, and how to put it right: it was
    entered for another server (settings_from)."""
    there = shown_origin(origin_of(address)) or netguard.shown(address)
    name = KEY_NAMES.get(slot, KEY_NAMES[NANOGPT])
    if not entered_for:
        return (f"The keyring didn't say which server the saved {name} API key was "
                f"entered for, so it isn't sent to {there}. Unlock the keyring, or paste "
                f"the key again in Settings → AI.")
    return (f"The saved {name} API key was entered for {shown_origin(entered_for)}, not "
            f"{there}, so it isn't sent there. To use it with {there}, open Settings → "
            f"AI and save, answering Yes when asked (Ask again… there, if you said No); or "
            f"paste the key for {there} there.")


def allowed(settings: dict) -> bool:
    """Whether Settings → Privacy lets anything be sent to the AI."""
    return bool(settings.get(privacy.AI, privacy.DEFAULTS[privacy.AI]))


def in_privacy_mode(settings: dict) -> bool:
    """Whether these settings send only to the private model."""
    return bool(settings.get(SETTING_PRIVACY_MODE))


def session_of(settings: dict) -> private_ai.PrivacySession | None:
    """The operation's PrivacySession, in Privacy Mode."""
    return settings.get(SESSION)


def active_model(settings: dict) -> str:
    """The model requests go to: the private one in Privacy Mode."""
    session = session_of(settings)
    if session is not None:
        return session.model
    if in_privacy_mode(settings):
        return settings.get(SETTING_PRIVATE_MODEL) or DEFAULT_PRIVATE_MODEL
    return settings[SETTING_MODEL]


def key_locked(settings: dict) -> bool:
    """Whether the AI may be asked but its key couldn't be read, the keyring being
    locked (or asking for its password now): a button that sends to the AI then
    asks the keyring to unlock first (gui/unlock.py), and nothing else does."""
    return allowed(settings) and bool(settings.get(KEY_LOCKED)) and not settings.get(SETTING_KEY)


def is_configured(settings: dict) -> bool:
    """Whether the AI may be asked: it's allowed, there's a key that can be
    sent, and in Privacy Mode, nothing stands in its way."""
    return allowed(settings) and bool(settings.get(SETTING_KEY)) and not not_ready(settings)


def not_ready(settings: dict) -> str:
    """Why the AI can't be asked, for saying so; empty when it can."""
    if not allowed(settings):
        return privacy.OFF[privacy.AI]
    moved = move_refusal(settings)
    if moved:
        return moved
    provider = settings.get(PROVIDER) or provider_of(settings.get(SETTING_BASE_URL))
    if not settings.get(SETTING_KEY):
        return settings.get(KEY_HELD) or (
            f"Set {'an' if provider in (ANTHROPIC, OTHER) else 'a'} "
            f"{KEY_NAMES[provider] if provider != OTHER else 'endpoint'} API key in "
            f"Settings → AI.")
    unfit = netguard.key_problem(settings.get(SETTING_KEY), _service(settings[SETTING_BASE_URL]))
    if unfit:
        return unfit
    if in_privacy_mode(settings):
        found = privacy_problems(settings, settings.get(SETTING_PRIVATE_MODEL), wait=False)
        if found:
            return "Privacy Mode is on, but " + found[0][0].lower() + found[0][1:]
        return ""
    insecure = netguard.problem(settings[SETTING_BASE_URL])
    if insecure:
        return insecure
    if private_ai.sealed_only(settings[SETTING_MODEL]) and provider != TINFOIL:
        return _sealed_only_message(settings[SETTING_MODEL])
    if sealed_ordinary(settings):
        found = privacy_problems(settings, settings[SETTING_MODEL], wait=False)
        if found:
            return found[0]
    return ""


def privacy_problems(settings: dict, model, wait: bool = True) -> list[str]:
    """Why `model` cannot be sent sealed or attested at the endpoint as these settings
    have it, as sentences; [] when it can. Nano-GPT's private/ and TEE/ models as ever
    (private_ai.problems); every model on Tinfoil's own API, end-to-end encrypted with
    Tinfoil's client; Chutes' -TEE models, end-to-end encrypted with this app's own
    client, which needs ML-KEM-768 from cryptography, and is always partial privacy, so
    never under Strict. `wait=False`, for the GUI thread, leaves out what is not yet
    known of Tinfoil's client."""
    url = settings.get(SETTING_BASE_URL) or ""
    provider = provider_of(url)
    model = str(model or "").strip()
    if provider == NANOGPT:
        return private_ai.problems(url, model, wait=wait)
    found = []
    insecure = netguard.problem(url)
    if insecure:
        found.append(insecure)
    if not model:
        found.append("No private model is set (Settings → AI).")
        return found
    if private_ai.searches(model):
        found.append(f"{model} asks for a web search, which only nano-gpt runs, and only "
                     f"by reading the request; Privacy Mode never searches. Leave out the "
                     f"\":online\".")
        return found
    if provider == TINFOIL:
        from . import sealed
        answer = sealed.available() if wait else sealed.known()
        if answer is not None and not answer[0]:
            found.append(answer[1])
        return found
    if provider == CHUTES:
        if not services.chutes_tee(model, url):
            found.append(f"{model} is not one of Chutes' -TEE models, the ones sent end-to-end "
                         f"encrypted (partial privacy): Chutes reads every other model's "
                         f"text. Choose a -TEE model, or Tinfoil or a Nano-GPT private/ model.")
            return found
        from . import chutes_e2ee
        refused = chutes_e2ee.mlkem_refusal()
        if refused:
            found.append(refused)
        elif settings.get(SETTING_STRICT):
            found.append(f"{model} is end-to-end encrypted to a Chutes instance, which is "
                         f"always partial privacy (the program holding the key is Chutes' "
                         f"own, admitted by its signature, not measured), and Strict "
                         f"refuses less than an enclave could prove: switch Strict off to "
                         f"use it, or choose Tinfoil or a Nano-GPT private/ model.")
        return found
    where = PROVIDERS[provider] if provider != OTHER else (services.host_of(url) or url)
    if private_ai.is_private_mode(model):
        found.append(f"{model} is end-to-end encrypted through nano-gpt, and the endpoint "
                     f"is {where}'s, not nano-gpt's.")
    elif private_ai.is_tee(model):
        found.append(f"{model} is one of nano-gpt's TEE models, and the endpoint is "
                     f"{where}'s, not nano-gpt's.")
    else:
        found.append(f"{where} has no attested or end-to-end encrypted models: Privacy "
                     f"Mode's are Nano-GPT's private/ and TEE/ models, Tinfoil's, and "
                     f"Chutes' -TEE ones. Choose one of those providers in Settings → AI.")
    return found


def _sealed_only_message(model: str) -> str:
    return (f"{str(model).strip()} is end-to-end encrypted, and is only ever sent sealed: "
            f"switch Privacy Mode on and choose it there (Settings → AI), or choose "
            f"another model.")


def kept_rank(settings: dict) -> int:
    """The least privacy these settings' operation must keep (KEPT), as levels.rank
    counts it: 0 when nothing is kept."""
    kept = settings.get(KEPT)
    return kept if isinstance(kept, int) and not isinstance(kept, bool) else 0


def carry_on(before: dict, after: dict, feature: str) -> dict:
    """`after`, Settings changed in a window whose operation began with `before` and has
    sent the AI something already: held to the privacy it began with, or the most it has
    had (KEPT), whichever is more, for whatever it sends from now on - its frames, the
    titles and menu text it has worked on go only to a model at that level or higher, on
    any service (levels.move_refusal, SealedLore's rule). `feature` names it in the
    refusal (move_refusal)."""
    floor = max(kept_rank(before), levels.rank(privacy_of(before)))
    return {**after, KEPT: floor, FEATURE: feature}


_LEVEL_OF_RANK = {2: levels.HIGHEST, 1: levels.PARTIAL, 0: levels.NOT_PRIVATE}


def move_refusal(settings: dict) -> str:
    """Why nothing may be sent with these settings, or "": their operation is held to
    more privacy than they now have (carry_on). In words naming the feature and both
    levels."""
    floor = kept_rank(settings)
    now = privacy_of(settings)
    if levels.rank(now) >= floor:
        return ""
    kept = levels.Privacy("tee", levels.NANOGPT_TEE) if floor == 1 \
        else levels.Privacy("sealed", levels.NANOGPT_PRIVATE)
    model = short_model_name(active_model(settings))
    feature = settings.get(FEATURE) or "This window"
    return (f"Nothing was sent: {feature} began with {levels.level_phrase(kept)}, and "
            f"{model} has {levels.level_phrase(now)}, so what it has worked on - frames, "
            f"titles, menu text - goes on only to "
            f"{levels.LEVEL_CHOICES[_LEVEL_OF_RANK[floor]]}. Close the window and open it "
            f"again to use {model}.")


def short_model_name(model: str) -> str:
    """"anthropic/claude-sonnet-5:online/kagi" as "claude-sonnet-5"."""
    return model.split(":", 1)[0].rsplit("/", 1)[-1]


# --- where it goes, in words -------------------------------------------------


def _service(url: str) -> str:
    provider = provider_of(url)
    if provider == NANOGPT:
        return "Nano-GPT"
    if provider != OTHER:
        return PROVIDERS[provider]
    try:
        host = (urlparse(str(url or "")).hostname or "").lower()
    except ValueError:
        host = ""
    return host or "the AI service"


def service_name(url: str) -> str:
    """Who the endpoint at `url` is, as a sentence names it: "Nano-GPT", "Tinfoil",
    "Chutes", "Anthropic", or its host."""
    return _service(url)


def privacy_of(settings: dict) -> levels.Privacy:
    """How private the AI's requests are as these settings send them, at one of the three
    levels (levels.py): the session's model at the endpoint, where there is one - in
    Privacy Mode, or for a model only ever sent sealed - and otherwise not private,
    whatever the model's id says (a TEE/ model outside Privacy Mode is not attested
    first)."""
    url = settings.get(SETTING_BASE_URL) or ""
    session = session_of(settings)
    if session is not None:
        return levels.privacy_at(session.model, url)
    if in_privacy_mode(settings) or sealed_ordinary(settings):
        return levels.privacy_at(active_model(settings), url)
    return levels.Privacy(plain_on=levels.CHUTES) if services.on_chutes(url) else levels.NONE


def level_words(settings: dict) -> str:
    """"Highest privacy", "Partial privacy" or "Not private", as the AI's requests go
    now (privacy_of)."""
    return privacy_of(settings).words


def model_privacy(settings: dict, model: str, private: bool = False) -> tuple[str, str]:
    """(a few words, what they mean) for `model` where it is chosen in Settings: the
    ordinary model at the endpoint (sent sealed there if it may only go so), or with
    `private` Privacy Mode's."""
    url = settings.get(SETTING_BASE_URL) or ""
    found = levels.privacy_at(model, url)
    if not private and not found.sealed and found.service != levels.CHUTES:
        found = levels.Privacy(plain_on=levels.CHUTES) if services.on_chutes(url) \
            else levels.NONE
    if not private and found.service == levels.NANOGPT_PRIVATE:
        return "Only in Privacy Mode", _sealed_only_message(model)
    label, note = found.label()
    return (label if label == found.words else f"{label} · {found.words}"), note


def destination(settings: dict, online: bool = False) -> tuple[str, str]:
    """Where a request goes and who can read it, as the end of a sentence
    that begins "Sends ...", and how it travels (outbound's CLEAR, TEE or
    SEALED): for the window to say before anything is sent.

    "to claude-sonnet-5 through Nano-GPT, which passes it on to whoever runs
    the model: both can read it" ... "sealed end to end to kimi-k3-1-pro's
    enclave, once it has been attested: Nano-GPT relays only ciphertext"."""
    model = active_model(settings)
    short = short_model_name(model)
    found = levels.privacy_at(model, settings[SETTING_BASE_URL])
    if in_privacy_mode(settings) or sealed_ordinary(settings):
        if found.service == levels.TINFOIL:
            return (f"sealed end to end to {short} through Tinfoil's router, once its "
                    f"enclave has been attested: Tinfoil relays only ciphertext (highest "
                    f"privacy)", outbound.SEALED)
        if found.service == levels.CHUTES:
            return (f"sealed end to end to an attested Chutes instance of {short}: Chutes "
                    f"relays only ciphertext (partial privacy: the program holding the "
                    f"key is Chutes' own, signed, not measured)", outbound.SEALED)
        if found.sealed:
            return (f"sealed end to end to {short}'s enclave, once it has been "
                    f"attested: Nano-GPT relays only ciphertext", outbound.SEALED)
        # Not "its enclave": most TEE/ models are attested as RedPill's gateway, and
        # the machine that runs the model is the gateway's word (what_was_attested).
        return (f"to {short}, attested first - most TEE/ models as RedPill's TEE "
                f"gateway, which passes the request on to the machine that runs the "
                f"model - and Nano-GPT's gateway can read it on the way", outbound.TEE)
    url = settings[SETTING_BASE_URL]
    service = _service(url)
    search = may_search(settings) and online
    if service == "Nano-GPT":
        where = (f"to {short} through Nano-GPT, which passes it on to whoever runs the "
                 f"model: both can read it")
        if private_ai.kind_of(model) == private_ai.TEE:
            where = (f"to {model} through Nano-GPT, which can read it: a TEE model, but "
                     f"outside Privacy Mode it isn't attested first")
        if search:
            where += (f", and {SEARCH_PROVIDERS.get(settings[SETTING_SEARCH], 'a search')} "
                      f"is sent a search about the show")
        return where, outbound.CLEAR
    if service == "Anthropic":
        return f"to {short} at Anthropic, which can read it", outbound.CLEAR
    if service == "Chutes":
        return (f"to {short} at Chutes, which can read it: Chutes' -TEE models are the "
                f"ones sent end-to-end encrypted", outbound.CLEAR)
    host = urlparse(url).hostname or url
    if netguard.is_local(host):
        return f"to {short} on {host}, on this computer's own network", outbound.CLEAR
    return f"to {short} at {host}, which can read it", outbound.CLEAR


def protection_label(settings: dict) -> str:
    """A few words for where the AI's requests go: "Privacy Mode: end-to-end
    encrypted"; for a TEE/ model what its newest attestation was of, where the
    operation has one - "Privacy Mode: TEE gateway attested" for RedPill's
    gateway, which is not the machine that runs the model (what_was_attested) -
    else "Privacy Mode: TEE, attested first"; or "Nano-GPT"."""
    found = levels.privacy_at(active_model(settings), settings[SETTING_BASE_URL])
    # The suite its requests are sealed with, once the operation's enclave says
    # (Attestation.sealing): " · post-quantum" or " · X25519 only".
    suite = _suite_of(settings)
    if sealed_ordinary(settings) and not in_privacy_mode(settings):
        return (f"{PROVIDERS[provider_of(settings[SETTING_BASE_URL])]}: end-to-end "
                f"encrypted{suite}")
    if in_privacy_mode(settings):
        if found.service in (levels.TINFOIL, levels.CHUTES):
            return f"Privacy Mode: end-to-end encrypted ({PROVIDERS[found.service]}){suite}"
        if found.sealed:
            return "Privacy Mode: end-to-end encrypted" + suite
        session = session_of(settings)
        attestation = session.attestation if session is not None else None
        if attestation is not None and attestation.kind == private_ai.TEE:
            return f"Privacy Mode: {attestation.headline.split(' (', 1)[0]}"
        return "Privacy Mode: TEE, attested first"
    return _service(settings[SETTING_BASE_URL])


def _suite_of(settings: dict) -> str:
    """The sealing suite of the operation's newest end-to-end encrypted attestation, as a
    label's suffix (private_ai.suite_suffix), or "" before one, or for another kind."""
    session = settings.get(SESSION)
    attestation = getattr(session, "attestation", None)
    if attestation is None or attestation.kind != private_ai.E2EE:
        return ""
    return private_ai.suite_suffix(getattr(attestation, "sealing", ""))


# --- message parts -----------------------------------------------------------


def text_part(text: str) -> dict:
    return {"type": "text", "text": text}


def image_part(jpeg: bytes) -> dict:
    data = base64.b64encode(jpeg).decode("ascii")
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{data}"}}


# --- requests ------------------------------------------------------------------


def endpoint_problem(url: str) -> str:
    """Why nothing may be sent to `url`, or empty when it may: https, or
    plain http only on this machine, its local network or an onion service
    (netguard)."""
    return netguard.problem(str(url or "")) or ""


def _without_frames(messages) -> list[dict]:
    """The messages with their pictures taken out: asking again about an
    answer already given needs no second look at the video, nor a second
    payment for the frames."""
    stripped = []
    for message in messages:
        content = message.get("content")
        if isinstance(content, list):
            content = [
                text_part("(a frame of the video, shown before)")
                if isinstance(part, dict) and part.get("type") == "image_url" else part
                for part in content
            ]
            message = {**message, "content": content}
        stripped.append(message)
    return stripped


def _prepared(url: str, api_key: str | None, body: dict | None = None,
              accept: str = "application/json") -> urllib.request.Request:
    """One request, ready to go by way of netguard - or Refused, before
    anything is sent, unless the address is https or on this machine's own
    network, and the key one that can be sent."""
    insecure = netguard.problem(url)
    if insecure:
        raise Refused(insecure)
    headers = {"Content-Type": "application/json", "Accept": accept}
    if api_key:
        unfit = netguard.key_problem(api_key, _service(url))
        if unfit:
            raise Refused(unfit)
        headers["Authorization"] = f"Bearer {api_key}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    return urllib.request.Request(url, data=data, headers=headers,
                                  method="POST" if data else "GET")


# What a request raises that _failed says in words: a malformed answer, cut
# short or too long a line, as much as a network that failed.
_REQUEST_ERRORS = (urllib.error.URLError, OSError, http.client.HTTPException, ValueError)


def _failed(exc: Exception, url: str) -> AIError:
    """What a request to `url` that went wrong raises (_REQUEST_ERRORS):
    Refused when netguard refused it before anything was sent, an AIError
    saying what went wrong otherwise - listed by the caller (chat) - in words
    that quote no password written into the address (netguard.reason). A
    redirect is followed by none of the AI's requests: it says where the
    endpoint pointed, and where to put its new address if it has moved."""
    if isinstance(exc, netguard.Redirected):
        return AIError(netguard.redirected(exc.source, exc.target, exc.code))
    if isinstance(exc, urllib.error.HTTPError):
        failure = AIError(_http_error_message(exc))
        failure.status = exc.code
        return failure
    if isinstance(exc, netguard.REFUSALS):
        return Refused(str(exc.reason))
    return AIError(netguard.reason(exc, url))


def _request(url: str, api_key: str | None, body: dict | None = None, timeout=TIMEOUT_SECONDS):
    """One request, by way of netguard (_prepared), and its answer as JSON. It
    follows no redirect, key or none: every request to the AI endpoint is
    one of the AI's (_failed says where it pointed)."""
    req = _prepared(url, api_key, body)
    try:
        with netguard.urlopen(req, timeout, follow_redirects=False) as resp:
            raw = netguard.read_body(resp)
    except _REQUEST_ERRORS as exc:
        raise _failed(exc, url) from exc
    try:
        return safejson.loads(raw.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AIError(f"the reply wasn't JSON: {exc}") from exc


def _tee_stream(url: str, api_key: str, body: dict, timeout=TIMEOUT_SECONDS) -> dict:
    """One request to a TEE/ model, streamed, its reply read whole: what
    _consume finds in it, with what the reply's check needs
    (private_ai.TeeClient.check_reply) - the hash of every byte the stream
    carried, [DONE] and whatever follows it too ("body_hash", None for a
    stream that did not arrive whole), those bytes, for the price nano-gpt
    takes out of them to be put back ("carried", tee_price), whether its
    headers say it changed them ("altered"), the receipt and route they
    name, and when the request was sent ("sent_at"), which the receipt must
    have been served after.

    Streamed because the record nano-gpt keeps of a TEE reply hashes the
    bytes of its stream as they came, while a reply asked for whole it
    rebuilds, so that its bytes match nothing. Its exact mode for whole
    replies (X-NanoGPT-TEE-Response: exact) would be the other way; but
    nearly every request here asks for a JSON object (response_format), which
    that mode is not known to take, and every other app of the family streams
    - DA Assistant and SealedLore, whose hashes were measured against every
    TEE/ model live. Nothing here shows a reply before it is whole, so
    streaming changes nothing else.

    An answer that carries no stream at all - a web page where the API was
    expected, a sign-in page on a local network - is an AIError naming its
    status and content type, never an empty reply. A body with "data:" lines
    is read whatever its content type says. From DA Assistant's
    llm._private_call and SealedLore's openai_compat (Nov 2026)."""
    request = _prepared(url, api_key, dict(body, stream=True), accept="text/event-stream")
    carried = tee_price.Carried()
    # When the request went: the reply's receipt must have been served after it, or it
    # was another request's (private_ai.TeeClient.check).
    sent_at = time.time()
    try:
        with netguard.urlopen(request, timeout, follow_redirects=False) as response:
            lines = _hashed_lines(response, carried)
            result = _consume(lines)
            whole = result["done"] and _read_to_the_end(lines)
            status = getattr(response, "status", None) or 200
            headers = getattr(response, "headers", None)
            answered = {str(name).lower(): str(value)
                        for name, value in (headers.items() if headers else ())}
            landed = response.geturl() if hasattr(response, "geturl") else url
    except _REQUEST_ERRORS as exc:
        raise _failed(exc, url) from exc
    if not result["data"]:
        kind = answered.get("content-type", "").split(";")[0].strip() or "no content type"
        moved = f", sent on to {netguard.shown(landed)}," if landed and landed != url else ""
        raise AIError(
            f"{netguard.shown(url)}{moved} answered HTTP {status} ({kind[:80]}) with no reply "
            f"in it, not the stream a chat endpoint sends. Check the endpoint's address in "
            f"Settings → AI: a web page answers like this where the API was expected (an "
            f"address without its /v1, say).")
    result["body_hash"] = "sha256:" + carried.hexdigest() if whole else None
    result["carried"] = carried if whole else None
    result["altered"] = private_ai.says_altered(
        {private_ai.ALTERED_HEADER: answered.get(private_ai.ALTERED_HEADER.lower())})
    result["receipt_id"] = answered.get("x-receipt-id") or answered.get("x-tee-signature-id")
    result["route"] = answered.get("x-tee-verification-route")
    result["sent_at"] = sent_at
    return result


def _hashed_lines(response, digest):
    """A stream's lines, every byte fed to `digest` as it is read: a TEE
    reply's record names the hash of the exact bytes the stream carried. As
    DA Assistant's llm._hashed_lines reads requests' chunks (Nov 2026), from
    urllib's answer; split by netguard.lines_of, in time linear in the
    stream's length, and no line longer than netguard.MAX_LINE_BYTES (a
    ValueError past it, said as the request's failure)."""
    def chunks():
        while True:
            chunk = response.read(512)
            if not chunk:
                return
            digest.update(chunk)
            yield chunk

    yield from netguard.lines_of(chunks())


def _read_to_the_end(lines) -> bool:
    """Read what is left of a stream after its [DONE], so that its hash is of
    every byte it carried. Whether it could be."""
    try:
        for _rest in lines:
            pass
    except _REQUEST_ERRORS:
        return False
    return True


def _http_error_message(exc: urllib.error.HTTPError) -> str:
    """What went wrong, from the body when it says (Nano-GPT returns
    {"error": {"message": ...}}) and from the status when it doesn't. The
    service's words go on one line, without what a reader cannot see."""
    detail = ""
    try:
        body = safejson.loads(netguard.read_error(exc).decode("utf-8"))
        error = body.get("error") if isinstance(body, dict) else None
        if isinstance(error, dict):
            detail = error.get("message") or ""
        elif isinstance(error, str):
            detail = error
    except Exception:
        pass
    hints = {
        401: "the API key was refused",
        402: "the Nano-GPT balance is empty",
        403: "the API key was refused",
        404: "no such endpoint or model",
        429: "rate limited - try again in a moment",
    }
    text = hints.get(exc.code, f"HTTP {exc.code}")
    detail = private_ai.unsealed_words(detail, 300)
    return f"{text}: {detail}" if detail else text


# Nano-GPT runs a web search for the model when this is on the model's name,
# with the provider after a slash.
ONLINE_SUFFIX = ":online"


def searches_the_web(settings: dict) -> bool:
    """Whether the endpoint can search the web for the model. The
    ":online" suffix is Nano-GPT's own; any other OpenAI-compatible service
    would take it for part of a model's name and refuse every request."""
    host = urlparse(str(settings.get(SETTING_BASE_URL) or "")).hostname or ""
    return host == NANO_GPT_HOST or host.endswith("." + NANO_GPT_HOST)


def may_search(settings: dict) -> bool:
    """Whether the model may have the web searched for it: the endpoint
    can, Settings → Privacy allows it, and it isn't Privacy Mode - where
    Nano-GPT would have to read the request to search for it."""
    if in_privacy_mode(settings):
        return False
    return searches_the_web(settings) and bool(
        settings.get(privacy.WEB_SEARCH, privacy.DEFAULTS[privacy.WEB_SEARCH])
    )


def model_name(settings: dict, online: bool = False) -> str:
    if in_privacy_mode(settings):
        return active_model(settings)
    model = settings[SETTING_MODEL]
    if not may_search(settings):
        # Not even when the model was set with the suffix already on.
        return model.split(ONLINE_SUFFIX, 1)[0] if searches_the_web(settings) else model
    if online and ONLINE_SUFFIX not in model:
        model += f"{ONLINE_SUFFIX}/{settings.get(SETTING_SEARCH) or DEFAULT_SEARCH}"
    return model


def _tightened(settings: dict) -> str:
    """Why these settings may send nothing more, now: what was switched off,
    or Privacy Mode switched on, in Settings since they were loaded. Empty
    when they may. Settings' own form is newer than the file, and is never
    held to it."""
    if settings.get(FROM_FORM):
        return ""
    live = store.load_app_settings()
    if not privacy.allowed(privacy.AI, live):
        return privacy.OFF[privacy.AI]
    if _on(live.get(SETTING_PRIVACY_MODE)) and not in_privacy_mode(settings):
        return (f"Privacy Mode was switched on after this began, so nothing more goes to "
                f"{short_model_name(settings[SETTING_MODEL])}. Start it again to use the "
                f"private model.")
    return ""


# --- what a model won't take --------------------------------------------------

# How many pictures a request may carry, where a model turned out to have a limit:
# {(address, model): limit}, for as long as the app runs. No list of models says it
# (Nano-GPT's has no field for it, Dec 2026): it is learned from the refusal.
_picture_limits: dict = {}
# How many a minute, or a day, is a limit on the account and not on a request.
_RATE_RE = re.compile(
    r"\b(?:per|an?|each|every)\s+(?:second|minute|hour|day|week|month)\b"
    r"|/\s*(?:s|sec|m|min|h|hr|hour|day)\b|\brate\b|\bquota\b", re.IGNORECASE)
_LIMIT_RE = re.compile(
    r"(?:max(?:imum)?|at most|up to|limit(?:ed)?|no more than|only|>)\D{0,24}?(\d+)"
    # A size, not a count: "maximum image size is 5 MB".
    r"(?![\d.]|\s*(?:[kmg]i?b\b|bytes|px\b|pixels|megapixels|x\s*\d))", re.IGNORECASE)

# What a request asks for that it can do without: not every model takes them, and one
# that doesn't refuses the whole request. Nano-GPT's own list has no temperature or
# reasoning_effort for anthropic/claude-sonnet-5, say (Dec 2026).
EXTRAS = ("temperature", "reasoning_effort", "response_format")
_EXTRAS_WORDS = re.compile(
    r"parameter|unsupported|not support|temperature|reasoning|response_format|json_object",
    re.IGNORECASE)
_no_extras: set = set()         # {(address, model)}: those that refused them
# How long Nano-GPT's list of models is waited for, to say why one failed.
WHY_SECONDS = 10


def _model_key(settings: dict) -> tuple[str, str]:
    return settings[SETTING_BASE_URL], active_model(settings)


def picture_limit(settings: dict) -> int | None:
    """The most pictures a request to the model may carry, where it has said so."""
    return _picture_limits.get(_model_key(settings))


def picture_limit_said(message: str, sent: int) -> int | None:
    """The limit in a refusal of `sent` pictures as too many ("A maximum of 10 image
    inputs is allowed per request"), or None when that isn't what it says."""
    if not re.search(r"image|picture|photo", message, re.IGNORECASE) or _RATE_RE.search(message):
        return None
    limits = [int(n) for n in _LIMIT_RE.findall(message)]
    return next((n for n in limits if 0 < n < sent), None)


def _model_trouble(settings: dict) -> str:
    """What Nano-GPT's public list of models says is wrong with the model - it isn't
    there, or is paused - or "". Asked without the key, only once a request has failed
    in a way that may be that."""
    base, model = _model_key(settings)
    if provider_of(base) != NANOGPT:
        return ""
    when, listed = _listings.get((NANOGPT, base), (None, None))
    if when is None or time.monotonic() - when >= LISTING_SECONDS:
        url = f"{base}/models?detailed=true"
        entry = outbound.begin(_service(url), url, "a request for its public list of models",
                               outbound.CLEAR, "Sends nothing about the videos, and no key")
        try:
            reply = _request(url, None, timeout=WHY_SECONDS)
        except AIError as exc:
            outbound.finish(entry, outbound.FAILED, str(exc))
            return ""
        outbound.finish(entry)
        found = reply.get("data") if isinstance(reply, dict) else None
        listed = {}
        for each in found if isinstance(found, list) else []:
            if isinstance(each, dict) and isinstance(each.get("id"), str):
                aliases = each.get("aliases")
                for name in (each["id"], *(aliases if isinstance(aliases, list) else ())):
                    listed.setdefault(str(name), each)
        _listings[(NANOGPT, base)] = (time.monotonic(), listed)
    if not listed:
        return ""
    # "model:thinking" is its own entry for some, and a way to ask for others.
    entry = listed.get(model) or listed.get(model.split(":")[0])
    where = "choose another in Settings → AI (List Models shows what there is)"
    if entry is None:
        return f"{model} isn't in Nano-GPT's list of models, so it may have been retired: {where}"
    if entry.get("available") is False:
        return f"Nano-GPT's list of models says {model} isn't available now: {where}"
    return ""


def _explained(exc: AIError, settings: dict, cancel=None) -> AIError:
    """A refusal that may be the model's being gone, with that said if it is. Nothing is
    looked up for it once Stop is pressed, or the AI is switched off."""
    if exc.status != 404 and not (exc.status in (400, 422) and re.search(
            r"model|parameter", str(exc), re.IGNORECASE)):
        return exc
    if (cancel is not None and cancel.is_set()) or _tightened(settings):
        return exc
    trouble = _model_trouble(settings)
    if not trouble:
        return exc
    explained = AIError(f"{exc} ({trouble}.)")
    explained.status = exc.status
    return explained


def chat(messages, settings: dict, **kwargs) -> str:
    """One chat completion (_chat, which says what it takes); returns the
    assistant's text. TooManyPictures, with the limit, when the model refused it
    for having more pictures than it takes: whoever built the messages can ask
    again with fewer in each request, and picture_limit knows from then on."""
    try:
        return _chat(messages, settings, **kwargs)
    except (NotConfigured, Refused, SearchUnavailable, Stopped, OutOfRequests):
        raise
    except AIError as exc:
        # Only a request refused as wrong says what the model takes: a 429 is how many
        # may be sent in a while.
        limit = picture_limit_said(str(exc), outbound.text_of(messages)[1]) \
            if exc.status in (None, 400, 413, 422) else None
        if limit is None:
            raise
        _picture_limits[_model_key(settings)] = limit
        raise TooManyPictures(str(exc), limit) from exc


def _chat(messages, settings: dict, *, json_reply: bool = True, online: bool = False,
          max_tokens: int = MAX_REPLY_TOKENS, temperature: float = 0.0,
          reasoning: str = REASONING_EFFORT, cancel=None, allowance=None,
          plain: bool = False) -> str:
    """One chat completion; returns the assistant's text.

    `messages` is the OpenAI shape: [{"role", "content"}], content a string
    or a list of parts (text_part / image_part). With json_reply the model
    is asked for a JSON object, which every Claude model honours. With
    `online` Nano-GPT searches the web for it first - the difference
    between guessing a show's setlist and reading it off setlist.fm - but
    never in Privacy Mode, where it goes only to the operation's private
    model, attested first (_private_chat).

    `cancel` (a threading.Event), once set - Detect Chapters' Stop - keeps the
    request from going if it hasn't yet: Stopped (_unless_stopped). One already
    sent is let go of by its caller.

    `allowance`, for a run that may make only so many requests: its spend() is
    called as each goes, one made again here included, and raises OutOfRequests
    to keep it from going. `plain`: without the settings a request can do
    without (EXTRAS), as it is asked again for a model that refused them.
    """
    if not is_configured(settings):
        raise NotConfigured(not_ready(settings))
    stopped = _tightened(settings)
    if stopped:
        raise NotConfigured(stopped)
    session = session_of(settings)
    searched = online
    if session is None and not settings.get(FROM_FORM):
        # The web search switched off since this began is off for it too.
        searched = online and privacy.allowed(privacy.WEB_SEARCH, store.load_app_settings())
    body = {
        "model": model_name(settings, searched and session is None),
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
        "reasoning_effort": reasoning,
    }
    if json_reply:
        body["response_format"] = {"type": "json_object"}
    text, pictures = outbound.text_of(messages)
    # Its provider's list may have to be fetched to tell: not once Stop is pressed.
    if pictures and not (cancel is not None and cancel.is_set()):
        blind = vision_refusal(settings, active_model(settings), pictures)
        if blind:
            outbound.record(_service(settings[SETTING_BASE_URL]), settings[SETTING_BASE_URL],
                            _what(text, pictures, active_model(settings)), outbound.CLEAR,
                            "Not sent", outbound.REFUSED, blind, text)
            raise Refused(blind)
    if session is not None:
        return _private_chat(body, messages, session, settings, cancel=cancel,
                             allowance=allowance)
    if private_ai.sealed_only(body["model"]):
        raise Refused(f"Nothing was sent. {_sealed_only_message(body['model'])}")
    # When in doubt, sealed: whatever the settings say, a sealed host or one of Chutes'
    # -TEE models is never sent anything in the clear (levels.plain_refusal).
    refused = levels.plain_refusal(settings[SETTING_BASE_URL], "this request",
                                   model=body["model"])
    if refused:
        raise Refused(refused)
    if protocol_of(settings[SETTING_BASE_URL]) == "anthropic":
        return _anthropic_chat(body, messages, settings, cancel=cancel, allowance=allowance)
    if provider_of(settings[SETTING_BASE_URL]) == CHUTES:
        from . import chutes
        # Chutes' models run on vLLM, which takes no reasoning effort: their chat
        # template switches thinking off, as its end-to-end encrypted requests do
        # (chutes.ChutesClient.body_for). Asked "low" without it, a model that thinks
        # spent a short reply's room thinking (live, Nov 16 2026).
        if str(reasoning or "").lower() in chutes.THINKING_OFF_EFFORTS:
            body["chat_template_kwargs"] = dict(chutes.THINKING_OFF)
    plain = plain or _model_key(settings) in _no_extras
    if plain:
        body = _without_extras(body)
    try:
        return _ordinary_chat(body, text, pictures, settings, searched, cancel, allowance)
    except SearchUnavailable:
        raise
    except AIError as exc:
        if (plain or exc.status not in (400, 422) or not _EXTRAS_WORDS.search(str(exc))
                or picture_limit_said(str(exc), pictures) is not None):
            explained = _explained(exc, settings, cancel)
            if explained is exc:
                raise
            raise explained from exc
    # Refused for something it was asked with, which is often one of the settings the
    # request can do without: once more with none of them. From the top, so that it is
    # held to Settings as they are by now: the AI or the web search may have been switched
    # off, or Privacy Mode on, while the first was out.
    answer = _chat(messages, settings, json_reply=json_reply, online=online,
                   max_tokens=max_tokens, temperature=temperature, reasoning=reasoning,
                   cancel=cancel, allowance=allowance, plain=True)
    _no_extras.add(_model_key(settings))
    return answer


def _without_extras(body: dict) -> dict:
    return {key: value for key, value in body.items() if key not in EXTRAS}


def _ordinary_chat(body: dict, text: str, pictures: int, settings: dict, online: bool,
                   cancel=None, allowance=None) -> str:
    """One request to an OpenAI-compatible endpoint, outside Privacy Mode, and the text
    of its reply. `text` and `pictures` are what outbound.text_of found in it."""
    url = f"{settings[SETTING_BASE_URL]}/chat/completions"
    where, protection = destination(settings, online)
    what = _what(text, pictures, body["model"])
    _may_go(settings, cancel, allowance, _service(url), url, what, protection, text)
    # Listed as it goes, waiting: its outcome - or Stop - when it comes.
    entry = outbound.begin(_service(url), url, what, protection, f"Sends it {where}", text,
                           stop=cancel)
    try:
        reply = _request(url, settings[SETTING_KEY], body)
        answer = reply_text(reply)
    except AIError as exc:
        refused = isinstance(exc, Refused)
        outbound.finish(entry, outbound.REFUSED if refused else outbound.FAILED, str(exc))
        if online and "web search provider" in str(exc).lower():
            raise SearchUnavailable(str(exc)) from exc
        raise
    except Exception as exc:  # listed, then on as before
        outbound.finish(entry, outbound.FAILED, f"{type(exc).__name__}: {exc}")
        raise
    outbound.finish(entry, how=f"Sent it {where}")
    return answer


def _status_said(message: str) -> int | None:
    """The HTTP status in the words of a client that raises no more than words."""
    said = re.match(r"HTTP (\d{3})\b", message)
    return int(said[1]) if said else None


def _anthropic_chat(body: dict, messages, settings: dict, cancel=None,
                    allowance=None) -> str:
    """One request to an endpoint that speaks Anthropic's Messages API - Anthropic's own,
    or Chutes' proxy of it - natively (anthropic.py): the key as Anthropic takes it, the
    request streamed and its reply read as OpenAI's, through netguard. Anthropic has no
    JSON mode: the prompts ask for a JSON object, and chat_json reads one however it is
    wrapped."""
    url = settings[SETTING_BASE_URL]
    service = _service(url)
    where, protection = destination(settings)
    text, pictures = outbound.text_of(messages)
    what = _what(text, pictures, body["model"])
    payload = {"model": body["model"], "messages": messages, "max_tokens": body["max_tokens"],
               "temperature": body.get("temperature")}
    if body.get("reasoning_effort"):
        payload["reasoning"] = {"effort": body["reasoning_effort"]}
    _may_go(settings, cancel, allowance, service, url, what, protection, text)
    entry = outbound.begin(service, url, what, protection, f"Sends it {where}", text,
                           stop=cancel)
    try:
        client = anthropic.AnthropicClient(url, settings[SETTING_KEY], session=netguard.Session(),
                                           request_timeout=TIMEOUT_SECONDS)
        with client.request(payload) as response:
            result = _consume(client.lines(response))
        answer = _answer_of(result)
    except (anthropic.AnthropicError, netguard.RequestError, ValueError, AIError) as exc:
        message = private_ai.unsealed_words(str(exc), 500) if not isinstance(exc, AIError) \
            else str(exc)
        refused = "nothing was sent" in message.lower() or "not https" in message.lower()
        outbound.finish(entry, outbound.REFUSED if refused else outbound.FAILED, message)
        failure = (Refused if refused else AIError)(message)
        failure.status = _status_said(message)
        raise failure from exc
    except Exception as exc:  # listed, then on as before
        outbound.finish(entry, outbound.FAILED, f"{type(exc).__name__}: {exc}")
        raise
    outbound.finish(entry, how=f"Sent it {where}")
    return answer


def vision_refusal(settings: dict, model: str, pictures: int) -> str:
    """Why `pictures` frames must not go to `model`, or "": its provider's own list says
    it cannot look at pictures (model_vision). Said before anything is sent, so that a
    request is never paid for that the model can only refuse, or answer blind."""
    if model_vision(settings, model) is not False:
        return ""
    frames = f"{pictures} frame{'s' if pictures != 1 else ''}"
    return (f"Nothing was sent. {short_model_name(model)} can't look at pictures, by "
            f"{_service(settings.get(SETTING_BASE_URL))}'s own list of its models, and this "
            f"sends {frames} of the video: choose a model that can in Settings → AI (List "
            f"Models shows only those).")


_listings: dict = {}            # (provider, base) -> (when, {id: entry}), the public lists
LISTING_SECONDS = 10 * 60


def _listed(provider: str, base: str):
    """A provider's public list of models, by id, fetched without the key and kept a
    while; None when it cannot be read."""
    key = (provider, base)
    when, entries = _listings.get(key, (None, None))
    if when is not None and 0 <= time.monotonic() - when < LISTING_SECONDS:
        return entries
    try:
        if provider == TINFOIL:
            from . import tinfoil_direct
            entries = tinfoil_direct.Listing(tinfoil_direct.base_of(base)).fetch()
        elif provider == CHUTES:
            from . import chutes
            entries = chutes.fetch_models()
        else:
            return None
    except private_ai.PrivacyError:
        return None
    _listings[key] = (time.monotonic(), entries)
    return entries


def entry_vision(entry) -> bool | None:
    """Whether a listed model can look at pictures, as its list says, or None."""
    if not isinstance(entry, dict):
        return None
    capabilities = entry.get("capabilities")
    if isinstance(capabilities, dict) and "vision" in capabilities:
        return bool(capabilities["vision"])
    architecture = entry.get("architecture")
    if isinstance(architecture, dict) and isinstance(architecture.get("input_modalities"), list):
        return "image" in architecture["input_modalities"]
    return None


def model_vision(settings: dict, model: str) -> bool | None:
    """Whether `model` can look at pictures at the endpoint: by Tinfoil's or Chutes' own
    public list, for Anthropic's Claude models yes; None where it isn't known (Nano-GPT's
    and other endpoints' models are listed only if they can: list_models)."""
    url = settings.get(SETTING_BASE_URL) or ""
    provider = provider_of(url)
    bare = services.bare_model(model)
    if provider in (TINFOIL, CHUTES):
        entries = _listed(provider, url)
        return entry_vision((entries or {}).get(bare)) if entries is not None else None
    if provider == ANTHROPIC:
        return True if anthropic.parse_model(bare)[0] in anthropic.FAMILIES else None
    return None


def _what(text: str, pictures: int, model: str) -> str:
    frames = f"{pictures} frame{'s' if pictures != 1 else ''} and " if pictures else ""
    return f"{frames}{len(text):,} characters of text, for {model}"


# --- Privacy Mode --------------------------------------------------------------


def _attestation_listener(session: private_ai.PrivacySession):
    """What a session's attestations are listed as: where the checks went,
    and what they found. They carry nothing about the videos."""

    under_way = []         # the attestation listed as it began, waiting for its end

    def listed(outcome, said):
        if under_way:
            outbound.finish(under_way.pop(), outcome, said)
        else:   # one the sealed client made by itself, told of once it was done
            outbound.record(
                _service(session.api_url), session.api_url,
                f"an attestation of {session.model}'s enclave",
                outbound.CHECK, _checked_with(session), outcome, said)

    def heard(event, detail):
        if event == "attesting":
            under_way.append(outbound.begin(
                _service(session.api_url), session.api_url,
                f"an attestation of {session.model}'s enclave",
                outbound.CHECK, _checked_with(session)))
        elif event == "attested":
            text, tone = private_ai.attestation_label(detail)
            # What was attested first, and what it leaves to someone's word.
            what = private_ai.what_was_attested(detail)
            # And what each shortfall costs, as every DA app says it (shortfall_tips).
            listed(outbound.SENT,
                   " ".join(part for part in (f"{text}.", what, detail.detail,
                                              *private_ai.shortfall_tips(detail)) if part))
        elif event == "refused":
            listed(outbound.REFUSED, str(detail))

    return heard


def _checked_with(session) -> str:
    service = getattr(session, "service", "")
    if service == levels.TINFOIL:
        return ("Asked Tinfoil's router (inference.tinfoil.sh) for its V3 attestation "
                "for a fresh nonce, and checked it on this computer with Tinfoil's V3 "
                "verifier: AMD's or Intel's certificates and the release's Sigstore "
                "record, which it carries; the connection is pinned to the TLS key it "
                "binds. Nothing else is asked, nothing about your videos, and no key")
    if service == levels.CHUTES:
        return ("Asked Chutes (api.chutes.ai) for the model's instances and their evidence "
                "for a fresh nonce, and checked each with Intel's and NVIDIA's attestation "
                "services and Chutes' published measurements, and that its quote binds the "
                "key a request is sealed to: nothing about your videos")
    if session.kind == private_ai.E2EE:
        return ("Asked nano-gpt's relay for the enclave's report, and checked it against "
                "AMD's or Intel's certificates (through Tinfoil's proxy, for AMD's) and "
                "Tinfoil's release record on Sigstore: a fresh nonce, nothing about "
                "your videos")
    return ("Asked nano-gpt for the model's own report and RedPill's gateway's, and "
            "checked them with Intel's and NVIDIA's attestation services: a fresh nonce "
            "for each, nothing about your videos")


def _private_chat(body: dict, messages, session: private_ai.PrivacySession,
                  settings: dict | None = None, cancel=None, allowance=None) -> str:
    """One request in Privacy Mode. In order, each step before anything
    reaches the model:

      - the enclave is attested (PrivacySession.ensure), or nothing is sent;
      - Stop, if pressed meanwhile, ends it there: nothing is sent (Stopped);
      - a private/ model's body is sealed to that enclave's key (sealed.py)
        and never goes anywhere unsealed; a TEE/ model's goes to the
        endpoint the session was made with, never to another.

    Afterwards the reply is checked - a TEE reply, streamed (_tee_stream),
    against the record its attestation's keys signed, for the exact bytes its
    stream carried, with RedPill's receipt beside it, looked up by the receipt
    and the route its headers name - and the receipt kept on the session for
    the window; and, where Settings → Privacy asked for it when the run began
    and still does, who ran a TEE reply's model, from RedPill's record of its
    session (_names_upstreams, private_ai.TeeClient.served_by)."""
    model = session.model
    text, pictures = outbound.text_of(messages)
    what = _what(text, pictures, model)
    if private_ai.searches(model):
        message = (f"Nothing was sent. {model} asks nano-gpt to search the web, which "
                   "Privacy Mode never does.")
        outbound.record(_service(session.api_url), session.api_url, what, outbound.CLEAR,
                        "Not sent", outbound.REFUSED, message, text)
        raise Refused(message)
    sealed = session.kind == private_ai.E2EE
    protection = outbound.SEALED if sealed else outbound.TEE
    # Not "to its attested enclave": that a TEE/ request reached it is the reply's
    # record's to show (private_ai.sent_label).
    service_kind = getattr(session, "service", "")
    if service_kind == levels.TINFOIL:
        where = (f"sealed end to end to {model} through Tinfoil's attested router, over a "
                 f"connection pinned to its attested TLS key: Tinfoil relays only "
                 f"ciphertext (highest privacy)")
    elif service_kind == levels.CHUTES:
        where = (f"sealed end to end to an attested Chutes instance of {model}: Chutes "
                 f"relays only ciphertext (partial privacy)")
    else:
        where = (f"sealed end to end to {model}'s attested enclave: Nano-GPT relays only "
                 f"ciphertext" if sealed else
                 f"to {model}, attested first, through Nano-GPT's gateway, which can read it")
    service = _service(session.api_url)
    # Nor is an enclave attested for a request that was stopped before it began.
    _unless_stopped(cancel, service, session.api_url, what, protection, text)
    try:
        attestation = session.ensure()
    except private_ai.PrivacyError as exc:
        outbound.record(service, session.api_url, what, protection, f"Sends it {where}",
                        outbound.REFUSED, str(exc), text)
        raise Refused(str(exc)) from exc
    # The attestation takes seconds (Sigstore, the enclave, its GPUs): a Stop
    # pressed meanwhile is for this request.
    _may_go(settings, cancel, allowance, service, session.api_url, what, protection, text)
    body = dict(body, model=model)
    # The suite a sealed request goes with, as its attestation says (Attestation.sealing):
    # every sealed call says it, the relay's X25519 too.
    suite = getattr(attestation, "sealing", "") if sealed else ""
    sealing = f"; sealed with {private_ai.SUITE_WORDS.get(suite, suite)}" if suite else ""
    checked = []            # a TEE reply's check, once it has one (_how)
    # This request's own receipt, not the session's newest: a request stopped part way
    # (Detect Chapters' Stop) can have its reply checked after the next one's.
    mine = []

    def how(verb):
        """How it travelled, and - for a TEE/ reply that came - whether its record
        shows the attested TEE received it (private_ai.sent_label)."""
        if not checked:
            return f"{verb} {where}{sealing}"
        return f"Sent it {where}{sealing}: {private_ai.sent_label(checked[0])[0]}"

    def still_wanted():
        """As _may_go, for a request listed, and counted, already."""
        if cancel is not None and cancel.is_set():
            raise Stopped(STOPPED)
        held = _tightened(settings) if settings is not None else ""
        if held:
            raise NotConfigured(held)

    # Listed as it goes, waiting: its outcome - or Stop - when it comes.
    entry = outbound.begin(service, session.api_url, what, protection, how("Sends it"), text,
                           stop=cancel)
    try:
        if sealed:
            answer = _sealed_chat(body, session, mine, still_wanted)
        else:
            result = _tee_stream(f"{session.api_url}/chat/completions", session.api_key,
                                 body)
            checked.append(session.check_reply(
                result["id"], receipt_id=result["receipt_id"],
                body_hash=result["body_hash"], route=result["route"],
                sent_at=result["sent_at"], name_upstream=_names_upstreams(settings or {}),
                altered=result["altered"], carried=result["carried"]))
            mine.append(checked[-1])
            answer = _answer_of(result)
    except private_ai.PrivacyError as exc:
        refused = "nothing was sent" in str(exc).lower()
        outbound.finish(entry, outbound.REFUSED if refused else outbound.FAILED, str(exc),
                        how=how("Sends it"))
        failure = (Refused if refused else AIError)(
            f"{exc}. Privacy Mode: nothing was sent in the clear")
        failure.status = _status_said(str(exc))
        raise failure from exc
    except AIError as exc:
        outbound.finish(entry, outbound.REFUSED if isinstance(exc, Refused) else outbound.FAILED,
                        str(exc), how=how("Sends it"))
        raise
    except Exception as exc:  # noqa: BLE001 - listed, then said, whatever it was
        outbound.finish(entry, outbound.FAILED, f"{type(exc).__name__}: {exc}",
                        how=how("Sends it"))
        raise AIError(f"the private request failed: {exc}") from exc
    receipt = mine[-1] if mine else None
    outbound.finish(entry, outbound.SENT,
                    f"{private_ai.attestation_label(attestation)[0]}; reply: "
                    f"{private_ai.receipt_label(receipt)[0]}. "
                    f"{private_ai.receipt_tip(receipt, private_ai.relay_of(session))}",
                    how=how("Sent it"))
    return answer


def _sealed_chat(body: dict, session: private_ai.PrivacySession, receipts=None,
                 still_wanted=None) -> str:
    """Seal `body` to the enclave, and open its reply. The router takes how
    hard a model thinks in each family's own spelling (sealed.shape_body),
    so the effort goes to it as {"effort": ...}, not as the top-level field
    the ordinary endpoint takes: asked that way, a model that thinks only
    when told to would think.

    `still_wanted` raises when the request isn't any more. The clients send one
    once more themselves when the enclave's key has changed - it couldn't be
    opened the first time, so it is no second request in a run's allowance -
    and say so before they seal it again (`reattested`)."""
    payload = dict(body)
    effort = payload.pop("reasoning_effort", None)
    if effort:
        payload["reasoning"] = {"effort": effort}
    client = session.sealed_client()
    accept = client.reattested

    def reattested(model, attestation):
        if still_wanted is not None:
            still_wanted()
        if accept is not None:
            accept(model, attestation)

    client.reattested = reattested
    try:
        with client.request(session.model, payload) as response:
            result = _consume(client.lines(response))
    finally:
        client.reattested = accept
    client.finish(result["finish_reason"], result["done"])
    receipt = session.check_reply(result["id"])
    if receipts is not None:
        receipts.append(receipt)
    return _answer_of(result)


def _answer_of(result: dict) -> str:
    """The text of a private reply's stream (_consume), or AIError for one
    that is no answer: an error it carried, a stream that ended with neither
    [DONE] nor a finish reason, a model that ran out of room before it
    answered, or nothing at all."""
    if result["error"]:
        raise AIError(result["error"])
    if not (result["done"] or result["finish_reason"]):
        raise AIError("the reply was cut off before it was complete")
    if result["finish_reason"] == "length" and not result["text"].strip():
        raise AIError("the model ran out of room before it answered - try again, or "
                      "another private model in Settings → AI")
    if not result["text"].strip():
        raise AIError("the model returned an empty reply")
    return result["text"]


def _consume(lines) -> dict:
    """Read an SSE stream - a TEE reply's, or a sealed one's, its lines
    decrypted as they come (sealed.PrivateModeClient.lines): {text, id,
    finish_reason, done, error, data}. An error in it is never read as text;
    `data` is whether it held a "data:" line at all. From DA Assistant's
    llm._consume, less what only a chat window needs."""
    text, response_id, finish_reason, done, error = "", None, None, False, None
    data = False
    for raw in lines:
        if not raw:
            continue
        line = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
        if not line.startswith("data:"):
            continue
        data = True
        line = line[5:].strip()
        if line == "[DONE]":
            done = True
            break
        try:
            chunk = safejson.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(chunk, dict):
            continue
        if response_id is None and isinstance(chunk.get("id"), str):
            response_id = chunk["id"]
        problem = chunk.get("error")
        if problem:
            message = problem.get("message") if isinstance(problem, dict) else problem
            error = private_ai.unsealed_words(message or "the request failed", 300)
            break
        choices = chunk.get("choices") or []
        choice = choices[0] if choices and isinstance(choices[0], dict) else None
        if choice is None:
            continue
        if choice.get("finish_reason"):
            finish_reason = choice["finish_reason"]
        delta = choice.get("delta") or {}
        piece = delta.get("content") if isinstance(delta, dict) else None
        if isinstance(piece, list):
            piece = "".join(p.get("text", "") for p in piece if isinstance(p, dict))
        if isinstance(piece, str):
            text += piece
    return {"text": text, "id": response_id, "finish_reason": finish_reason,
            "done": done, "error": error, "data": data}


def check_attestation(settings: dict) -> private_ai.PrivacySession:
    """Attest the private model's enclave now, sending nothing for it to read
    (and paying nothing): Settings' Check Attestation. Returns the session,
    whose `attestation` says what it proved; raises AIError when it didn't."""
    if not allowed(settings):
        raise NotConfigured(privacy.OFF[privacy.AI])
    model = settings.get(SETTING_PRIVATE_MODEL)
    found = privacy_problems(settings, model, wait=True)
    if found:
        raise Refused(" ".join(found))
    service = levels.privacy_at(model, settings[SETTING_BASE_URL]).service
    if settings.get(KEY_HELD) and service == levels.NANOGPT_TEE:
        # A TEE/ model's report is nano-gpt's to give, with the key: not to this server.
        raise Refused(settings[KEY_HELD])
    # Tinfoil's router, and a Chutes model's instances as far as Chutes' public evidence
    # shows them, can be attested without a key: then nothing is sent with one.
    keyless = not settings.get(SETTING_KEY) and service in (levels.TINFOIL, levels.CHUTES)
    session = _session(settings, keyless=keyless)
    try:
        session.ensure()
    except private_ai.PrivacyError as exc:
        raise Refused(str(exc)) from exc
    return session


# --- replies -------------------------------------------------------------------


def with_search(settings: dict, provider: str) -> dict:
    return {**settings, SETTING_SEARCH: provider}


def reply_text(reply) -> str:
    """The assistant's text out of a chat-completions reply."""
    if not isinstance(reply, dict):
        raise AIError("unexpected reply")
    error = reply.get("error")
    if error:
        message = error.get("message") if isinstance(error, dict) else str(error)
        raise AIError(private_ai.unsealed_words(message, 300) or "the request failed")
    choices = reply.get("choices") or []
    if not choices:
        raise AIError("the model returned no reply")
    message = choices[0].get("message") or {}
    if choices[0].get("finish_reason") == "length" and not (message.get("content") or "").strip():
        raise AIError("the model ran out of room before it answered - try again, or "
                      "a bigger model in Settings → AI")
    content = message.get("content")
    if isinstance(content, list):
        content = "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    if not isinstance(content, str) or not content.strip():
        raise AIError("the model returned an empty reply")
    return content


def chat_json(messages, settings: dict, *, cancel=None, **kwargs) -> dict:
    """chat(), parsed as a JSON object - asking once more, with what was
    wrong, if it isn't one. Claude has no JSON mode of its own, and a song
    title with a quote in it ("Path of Embers" in quotes, say) now and
    then comes back unescaped. Never once `cancel` is set: an answer that came
    after Stop isn't used, not even to ask again (Stopped)."""
    text = chat(messages, settings, cancel=cancel, **kwargs)
    try:
        return parse_json_reply(text)
    except AIError as exc:
        if cancel is not None and cancel.is_set():
            raise Stopped("Stopped: its answer isn't used, and nothing more is asked") \
                from exc
        retry = [*_without_frames(messages), {"role": "assistant", "content": text},
                 {"role": "user", "content": (
                     f"That isn't valid JSON ({exc}). Send the same answer again as one "
                     "valid JSON object, escaping any double quotes inside strings, and "
                     "nothing else."
                 )}]
        return parse_json_reply(chat(retry, settings, cancel=cancel, **kwargs))


def parse_json_reply(text: str) -> dict:
    """The JSON object in a reply, tolerating a model that wrapped it in a
    ``` fence or said a few words first."""
    text = text.strip()
    try:
        value = safejson.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise AIError("the model's reply wasn't JSON") from None
        try:
            value = safejson.loads(text[start:end + 1])
        except json.JSONDecodeError as exc:
            raise AIError(f"the model's reply wasn't valid JSON: {exc}") from None
    if not isinstance(value, dict):
        raise AIError("the model's reply wasn't a JSON object")
    return value


# --- the models on offer -------------------------------------------------------


# The models worth suggesting, and what to say about them. Every AI part of
# this app was tried out with the first; the others are the endpoint's own
# list, as it describes them.
RECOMMENDED = {
    DEFAULT_MODEL: "tested with this app - recommended",
    "anthropic/claude-opus-5.5": "more careful, several times the price",
}
# The same, for Privacy Mode: the end-to-end encrypted models that can see.
PRIVATE_RECOMMENDED = {
    DEFAULT_PRIVATE_MODEL: "post-trained from Kimi K3, always reasons - the default",
    "private/deepseek-v4-1-flash-1214": "quicker and far cheaper, less sure of a setlist",
}
# What nano-gpt charges for a private/ model over its TEE/ twin (Nov 2026).
PRIVATE_MODE_MARKUP = 1.05
TEE_NOTE = "a TEE model: attested before anything is sent only in Privacy Mode"


def list_models(settings: dict, vision_only: bool = True) -> list[dict]:
    """The models the endpoint offers that can look at pictures - which
    everything here needs - as [{"id", "name", "vision", "price", "note"}]:
    the recommended ones first, then the other Claude models, then the rest.
    `vision` is None for an endpoint that doesn't say, whose models are all
    listed (see vision_known). The key is optional but gives real prices.
    Tinfoil's and Chutes' lists are their public ones, read without the key;
    Anthropic's API lists its own, with the key. Each says how private it is."""
    if not allowed(settings):
        raise NotConfigured(privacy.OFF[privacy.AI])
    provider = provider_of(settings[SETTING_BASE_URL])
    if provider in (TINFOIL, CHUTES, ANTHROPIC):
        return _provider_models(settings, provider, vision_only)
    reply = _request(
        f"{settings[SETTING_BASE_URL]}/models?detailed=true",
        settings.get(SETTING_KEY) or None,
        timeout=30,
    )
    entries = [e for e in reply.get("data") or [] if isinstance(e, dict) and e.get("id")]
    known = any(isinstance(e.get("capabilities"), dict) for e in entries)
    models = []
    for entry in entries:
        if private_ai.sealed_only(entry["id"]):
            continue  # only ever sent sealed: Privacy Mode's list has them
        capabilities = entry.get("capabilities")
        vision = bool(capabilities.get("vision")) if isinstance(capabilities, dict) else None
        if vision_only and known and not vision:
            continue
        models.append({
            "id": entry["id"],
            "name": entry.get("name") or entry["id"],
            "vision": vision,
            "price": _price(entry.get("pricing")),
            "note": RECOMMENDED.get(entry["id"], "") or (
                TEE_NOTE if private_ai.is_tee(entry["id"]) else ""),
        })
    order = list(RECOMMENDED)
    models.sort(key=lambda m: (
        order.index(m["id"]) if m["id"] in order else len(order),
        not m["id"].startswith("anthropic/"),
        m["id"],
    ))
    return models


def _provider_entries(settings: dict, provider: str) -> dict:
    """Tinfoil's, Chutes' or Anthropic's list of models, by id (AIError when it can't be
    read): Tinfoil's and Chutes' public ones without the key, Anthropic's with it."""
    base = settings[SETTING_BASE_URL]
    try:
        if provider == TINFOIL:
            from . import tinfoil_direct
            entries = tinfoil_direct.Listing(tinfoil_direct.base_of(base)).fetch()
        elif provider == CHUTES:
            from . import chutes
            entries = chutes.fetch_models()
        else:
            insecure = netguard.problem(anthropic.messages_url(base))
            if insecure:
                raise Refused(insecure)
            entries = anthropic.list_models(netguard.Session(), base,
                                            settings.get(SETTING_KEY) or "")
    except (private_ai.PrivacyError, anthropic.AnthropicError) as exc:
        raise AIError(str(exc)) from exc
    _listings[(provider, base)] = (time.monotonic(), entries)
    return entries


def _listed_model(settings: dict, entry: dict, private: bool = False) -> dict:
    """One model of a provider's list as Settings shows it, with how private it is."""
    vision = entry_vision(entry)
    if vision is None and "claude" in str(entry.get("id", "")).lower():
        vision = True           # Anthropic's lists say nothing of it; every Claude can see
    label, _note = model_privacy(settings, entry["id"], private=private)
    return {"id": entry["id"], "name": entry.get("name") or entry["id"], "vision": vision,
            "price": _price(entry.get("pricing")), "note": label,
            "kind": private_ai.E2EE if levels.privacy_at(
                entry["id"], settings[SETTING_BASE_URL]).sealed else None}


def _provider_models(settings: dict, provider: str, vision_only: bool) -> list[dict]:
    entries = _provider_entries(settings, provider)
    models = [_listed_model(settings, entry) for entry in entries.values()
              if isinstance(entry, dict) and isinstance(entry.get("id"), str)]
    if vision_only and vision_known(models):
        models = [m for m in models if m["vision"]]
    first = PROVIDER_MODELS.get(provider)
    # The recommended one, then those sent end-to-end encrypted (Chutes' -TEE ones),
    # then the rest.
    models.sort(key=lambda m: (m["id"] != first, m["kind"] is None, m["id"].lower()))
    return models


def list_private_models(settings: dict) -> list[dict]:
    """The models Privacy Mode can use that can look at pictures, as
    list_models gives them, each with its "kind" (private_ai.E2EE or TEE):
    nano-gpt's Private Mode models first - end-to-end encrypted, from its
    relay's public list, with what each can do and costs from its TEE/ twin
    - then its TEE/ models. No key is sent for either list."""
    if not allowed(settings):
        raise NotConfigured(privacy.OFF[privacy.AI])
    from . import sealed

    base = settings[SETTING_BASE_URL]
    provider = provider_of(base)
    if provider in (TINFOIL, CHUTES):
        # Tinfoil's every model, end-to-end encrypted (highest privacy); Chutes' -TEE
        # ones (partial privacy), from their public lists.
        entries = _provider_entries(settings, provider)
        models = [_listed_model(settings, entry, private=True) for entry in entries.values()
                  if isinstance(entry, dict) and isinstance(entry.get("id"), str)
                  and levels.privacy_at(entry["id"], base).sealed]
        models = [m for m in models if m["vision"] is not False]
        first = PROVIDER_MODELS.get(provider)
        models.sort(key=lambda m: (m["id"] != first, m["id"].lower()))
        return models
    if not searches_the_web(settings):
        raise Refused("Privacy Mode's models are Nano-GPT's private/ and TEE/ models, "
                      "Tinfoil's and Chutes' -TEE ones, and the endpoint on the AI tab is "
                      f"{_service(base)}'s, which has none.")
    relay = _request(sealed.private_list_url(base), None, timeout=30)
    private_ids = sealed.private_ids_in(relay)
    listed = _request(f"{base}/models?detailed=true", None, timeout=30)
    entries = [e for e in listed.get("data") or [] if isinstance(e, dict)
               and isinstance(e.get("id"), str)]
    twins = {sealed.twin_key(e["id"]): e for e in entries if private_ai.is_tee(e["id"])}
    models = []
    for model_id in private_ids:
        twin = twins.get(sealed.twin_key(model_id)) or {}
        capabilities = twin.get("capabilities")
        vision = bool(capabilities.get("vision")) if isinstance(capabilities, dict) else None
        if vision is False:
            continue
        pricing = twin.get("pricing")
        if isinstance(pricing, dict):
            pricing = {k: v * PRIVATE_MODE_MARKUP if isinstance(v, int | float) else v
                       for k, v in pricing.items()}
        models.append({
            "id": model_id, "name": f"{twin.get('name') or model_id} (end-to-end encrypted)",
            "vision": vision, "price": _price(pricing), "kind": private_ai.E2EE,
            "note": PRIVATE_RECOMMENDED.get(model_id, "end-to-end encrypted"),
        })
    for entry in entries:
        if not private_ai.is_tee(entry["id"]):
            continue
        capabilities = entry.get("capabilities")
        if not (isinstance(capabilities, dict) and capabilities.get("vision")):
            continue
        models.append({
            "id": entry["id"], "name": entry.get("name") or entry["id"], "vision": True,
            "price": _price(entry.get("pricing")), "kind": private_ai.TEE,
            "note": "TEE: attested first - most as RedPill's gateway - but Nano-GPT's "
                    "gateway can read what is sent",
        })
    order = list(PRIVATE_RECOMMENDED)
    models.sort(key=lambda m: (m["kind"] != private_ai.E2EE,
                               order.index(m["id"]) if m["id"] in order else len(order),
                               m["id"]))
    return models


def vision_known(models: list[dict]) -> bool:
    """Whether the endpoint said which of its models can see pictures."""
    return any(m.get("vision") is not None for m in models)


def _price(pricing) -> str:
    """"$2 / $10 per million tokens" from an endpoint's pricing, if given."""
    if not isinstance(pricing, dict):
        return ""
    prompt, completion = pricing.get("prompt"), pricing.get("completion")
    if not isinstance(prompt, int | float) or not isinstance(completion, int | float):
        return ""
    return f"${prompt:g} in / ${completion:g} out per million tokens"


def ping(settings: dict) -> str:
    """A tiny request to check the key and model work; returns the model's
    word back. A private model that always thinks is given room to, which it
    is billed for only as it uses - as is a model on Anthropic's API, where the newest
    always think, or on Chutes or Tinfoil, many of whose models reason."""
    roomy = session_of(settings) is not None or in_privacy_mode(settings) \
        or provider_of(settings[SETTING_BASE_URL]) in (ANTHROPIC, CHUTES, TINFOIL)
    return chat(
        [{"role": "user", "content": "Reply with the single word OK."}],
        settings, json_reply=False, max_tokens=1024 if roomy else 5,
    ).strip()
