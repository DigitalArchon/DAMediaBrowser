# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Privacy Mode: the AI asked only of models that run in an attested enclave.

nano-gpt offers two kinds, and this module is the one place that tells them
apart:

  TEE/*      Run inside a trusted execution environment. Before anything is
             sent, the enclave is attested (below), and every reply of a
             provider that signs them is checked against the record of it
             that the attested key signed (Chutes signs none). The text
             still passes nano-gpt's gateway in the clear: attestation
             proves where the model runs, not that nano-gpt cannot read it.
             And most of them (all but Chutes' own, in Nov 2026) are
             attested as RedPill's gateway, which passes requests on to the
             model's host: that attestation is partial, since it does not
             show the model's own enclave (TeeClient._attest_signing_key,
             _attest_gateway), and says so (Attestation.attested,
             what_was_attested).
  private/*  nano-gpt's Private Mode: end-to-end encrypted. The body - the
             frames, the file and folder names, the tracklist - is sealed on
             this machine to a key only the attested enclave holds, and the
             reply comes back sealed the same way; nano-gpt relays
             ciphertext. See sealed.py.

Ported from DA Assistant's privacy.py (Nov 2026), itself from StoryLoom:
the attestation (TeeClient, and dcap.py, nras.py, ethsig.py under it) is
theirs line for line, with netguard's Session for requests; the session is
this app's, which asks one model per operation rather than holding a chat.
What matters here:

- `GET {base}/tee/attestation?model=&nonce=` returns the enclave's signing
  address, an Intel TDX quote whose report data is that address, zero
  padding, then our nonce - so the hardware quote itself binds the key that
  signs replies to *this* request - and NVIDIA GPU evidence, made with the
  same nonce. The quote is verified up to Intel's root, for revocation and
  for its TCB status (dcap.py); the GPU evidence goes to NVIDIA's
  attestation service, whose signed verdict is checked in turn (nras.py).
  With `&report=aci` (Nov 10 2026) it is RedPill's gateway's own report,
  whose quote binds the gateway's whole keyset - the keys that sign each
  reply's record among them - to our nonce (TeeClient._attest_gateway).
  Both are asked for, each with its own nonce.
- `GET {base}/tee/signature/{receipt or completion id}` returns a text and
  an EIP-191 signature; the signer recovered from them (ethsig.py) must be
  a key the attestation bound: the attested address, or a key of the
  keyset the gateway's quote binds. Since Nov 2026 (RedPill's signed
  receipts, and nano-gpt's lookup by the receipt id a reply's headers name)
  the text's response hash is that of the exact bytes the stream carried,
  so a reply is "verified" for the text that came, and RedPill's receipt
  beside it is held to the same hashes (TeeClient.check_reply). Neither hash
  is of what this app sent: the request is hashed as nano-gpt passed it on.
  Every TEE request is streamed (ai._tee_stream). By late Dec 2026 nano-gpt
  changed every reply RedPill serves after the gateway had signed it, streams
  too, and said so in a header (says_altered), its exact mode
  (`X-NanoGPT-TEE-Response: exact`) asked for or not. What it takes out is
  what RedPill charged, which is found and put back (tee_price), and the
  reply compared then: "verified" if that makes it the one signed.

What attestation proves is genuine, current Intel hardware (and NVIDIA GPUs,
where their evidence is offered) holding a live key bound to this request's
nonce. Not which software runs there: no measurement in the quote is
compared with a published one.

An operation's privacy is decided once, when it starts (ai.settings_from
makes its PrivacySession), and never relaxed: its model is copied then, so
switching Privacy Mode off, or choosing another model, leaves a run already
going exactly as it was. So is whether its attestation is strict: an
attestation that proved less than it could is then refused rather than
used, and a TEE reply that proved less than a verified one has its model
attested again before anything more is sent to it.
"""

import base64
import binascii
import hashlib
import json
import re
import secrets
import threading
import time
import unicodedata
from contextlib import contextmanager
from dataclasses import dataclass, field
from urllib.parse import quote, urljoin, urlparse

from . import dcap, netguard, nras, safejson, tee_price
from .ethsig import keccak256, recover_personal

NRAS_URL = "https://nras.attestation.nvidia.com/v3/attest/gpu"
TIMEOUT_SECONDS = 30
# Chutes' evidence can take about a minute (nano-gpt, Nov 10 2026; SealedLore measured
# 6-25 s for 12-43 instances that day), so an attestation is waited for longer than the
# other requests.
ATTESTATION_TIMEOUT_SECONDS = 90
# One attestation, all of it, is given this long: a request of it waits for what is left,
# and none is begun once it has passed (TeeClient._left). The reports may live under three
# paths, each asked in turn, for the gateway's report and then the model's own: with 90
# seconds each to answer, an address that never did kept a model "attesting..." for nine
# minutes. Three minutes is a gateway's report, a model's own that timed out upstream (a
# 504, about a minute) asked for once more, and Intel's and NVIDIA's checks, with room to
# spare. From DA Toolkit's llm/tee.py (Nov 2026).
ATTEMPT_SECONDS = 180
# How long a request waits for another's attestation of the same model: as long as one
# may take, and a little more.
WAIT_BEHIND_SECONDS = ATTEMPT_SECONDS + 60
# NanoGPT's API answers at both: its own proxy's default is api.nano-gpt.com since
# 0.2.33 (Dec 2026), and nano-gpt.com is the one for IPv6-only networks.
PRIVATE_MODE_HOSTS = frozenset({"nano-gpt.com", "api.nano-gpt.com"})
# How old a TEE/ model's attestation may grow, on the boot clock, before the next send
# to it attests it again: an enclave restarted, moved or replaced since is found within
# this, as the end-to-end encrypted one is within sealed.MAX_AGE_SECONDS.
TEE_MAX_AGE_SECONDS = 15 * 60

TEE = "tee"
E2EE = "e2ee"

# What an attestation of RedPill's gateway lacks (TeeClient._attest_signing_key,
# _attest_gateway): it is shown in amber, and Strict refuses it.
GATEWAY_SHORTFALL = "RedPill's gateway, not the model's host"
# And what one lacks whose quote binds the key that signs each reply's record but not
# the gateway's receipt keys beside it: one nano-gpt has no report of the gateway's own
# for, or whose keys that report does not include the signing key among.
RECEIPT_KEYS_LOOSE = "receipt keys not in the quote"
# And what one lacks whose GPU evidence NVIDIA vouched for, made with our nonce, but which
# the attested machine's quote does not commit to: nano-gpt's report binds the signing key
# (or the gateway's keyset) and our nonce, and nothing of the GPUs, so they may be another
# machine's - the model's host's, say, passed on. A Chutes instance's quote binds its GPU
# evidence's nonce (_check_instance), so its GPUs are its own. From SealedLore (Nov 11
# 2026).
GPUS_LOOSE = "GPUs not tied to the quote"
# And what one of a model Chutes serves lacks when nano-gpt gave no report of RedPill's
# gateway for it, for any reason but that RedPill does not serve it (a 400): whether the
# gateway answers it instead now and then, unattested, is not known (_attest_instances).
GATEWAY_UNCHECKED = "RedPill's gateway unchecked"
# The GPUs NVIDIA did not vouch for (_check_gpus): no evidence offered, its attestation
# service out of reach, or its signing keys. A TEE/ model's attestation is partial for
# them; a Chutes instance with any is left out by Chutes' own end-to-end encryption
# (chutes.py): the model runs on those GPUs, and a request is sealed to that instance
# alone. From SealedLore (tee.py).
NO_GPU_EVIDENCE = "no GPU evidence"
GPUS_UNVERIFIED = "GPUs unverified"
NVIDIA_UNCHECKED = "NVIDIA signature unchecked"
GPU_SHORTFALLS = frozenset({NO_GPU_EVIDENCE, GPUS_UNVERIFIED, NVIDIA_UNCHECKED})
# Chutes' own end-to-end encryption (chutes.py), always partial: the VM image is measured,
# but the workload in it that makes, binds and uses the encryption key (Chutes' aegis
# library, a closed binary) is admitted by Chutes' signature, not measured; and the
# measurements it is held to are Chutes' published list, not rebuilt here. And what the
# keyless check cannot show: that the hardware binds the key a request would be sealed
# to (only Chutes' discovery, with the key, names each instance's key).
WORKLOAD_UNMEASURED = "the workload holding the key unmeasured (Chutes signs it)"
MEASUREMENTS_LISTED = "measurements from Chutes' own list"
KEY_BINDING_UNCHECKED = "the key binding unchecked (it needs a Chutes key)"

# RedPill's public records of its gateway's sessions with the machines that run the
# models (Settings > Privacy, "Name the provider behind each TEE reply", off by default:
# TeeClient.served_by). Each receipt's `upstream.verified` names its session by the
# sha256 of the record's RFC 8785 JSON, so the attested gateway's signature pins the
# record whoever serves it. No key goes with it. From SealedLore (44e145d, Nov 11 2026).
SESSION_RECORDS = "https://api.redpill.ai/v1/aci/sessions/"
# A record past this is never read: a Chutes instance's is megabytes (3.4 MB for
# TEE/deepseek-v3.2, SealedLore, Nov 11 2026), and its replies spread over instances
# with a session each, so it would be megabytes nearly every message. The others were
# 3 KB to 0.3 MB, one an hour a model.
SESSION_RECORD_MAX_BYTES = 1_000_000
# Records already read, by session id (content-addressed, so the same for every
# client): a session serves every reply to its provider for about an hour.
SESSION_RECORDS_KEPT = 64
_records = {}
_records_lock = threading.Lock()
# RedPill's names for its upstreams as a reply's mark shows them (upstream_label); any
# other is shown as RedPill writes it.
_UPSTREAM_LABELS = {
    "tinfoil": "Tinfoil",
    "phala": "Phala",
    "fortanix": "Fortanix",
    "armet": "Armet",
    "near-ai": "NEAR AI",
    "0g-private-computer": "0G",
    "chutes": "Chutes",
    "privatemode": "Privatemode",
}

# A stream's receipt is complete just after the stream ends (nano-gpt's own example
# waits up to about 20 seconds): a reply that names one is looked up again meanwhile.
RECEIPT_WAIT_SECONDS = 20
RECEIPT_RETRY_SECONDS = 2
# A receipt is this request's only if the gateway served it between the request being
# sent and now: the response's hash alone ties a receipt to a stream, and a relay could
# hand back an earlier signed stream with its receipt. This much leeway either way, for
# this computer's clock and the gateway's not quite agreeing. From SealedLore (1a61096).
RECEIPT_CLOCK_SKEW_SECONDS = 5 * 60
# Models whose streams nano-gpt rebuilds from the upstream's, so that their bytes never
# match the record's hash (nano-gpt, Nov 2026).
REBUILT_STREAMS = frozenset({"TEE/gemma-4-31b-it"})
# And how nano-gpt says of one reply that it changed it after the gateway signed it: live
# (Dec 26 2026), every reply RedPill serves, streamed or not, asked for exactly or not,
# where its documentation still has streams passed on unchanged. What it changed was the
# price RedPill charged, taken out, and nothing else (tee_price).
ALTERED_HEADER, ALTERED = "X-NanoGPT-TEE-Response", "sanitized"


def says_altered(headers):
    """Whether a TEE reply's `headers` say nano-gpt changed it on its way (ALTERED)."""
    return (headers.get(ALTERED_HEADER) or "").strip().lower() == ALTERED

# What one reply's check found (TeeClient.check_reply). See Receipt.
VERIFIED = "verified"        # TEE: the attested key signed its record, for these bytes
SIGNED = "signed"            # TEE: the attested key signed its record; bytes not compared
FAILED = "failed"            # TEE: another key signed it, other bytes, or its receipt fails
UNCHECKED = "unchecked"      # TEE: no record could be read, or it could not be judged
SEALED = "sealed"            # E2EE: it came back sealed by the attested enclave

TEE_NOTE = ("TEE: attested before anything is sent to it - most as RedPill's gateway, "
            "which passes each request on to the machine that runs the model - and each "
            "reply checked against the record the attested key signs for it, where its "
            "provider signs one. The text passes nano-gpt's gateway in the clear.")
# Settings → Privacy, under "Name the provider behind each TEE reply" (ai's
# SETTING_NAME_UPSTREAMS, TeeClient.served_by): what it does, and whom it tells. From
# SealedLore's TEE_UPSTREAMS_NOTE (44e145d, Nov 11 2026), by way of DA Assistant's.
UPSTREAMS_NOTE = (
    "Most TEE models are attested as RedPill's gateway, which passes each request on to "
    "the provider that runs the model. With this on, after a TEE reply checks out the app "
    "asks RedPill which provider that was (Phala, Fortanix, NEAR AI, 0G, Tinfoil…) and "
    "shows it beside the reply's mark. This connects to api.redpill.ai directly, not "
    "through Nano-GPT, so RedPill sees this computer's internet address (or the proxy's, "
    "if the environment sets one) and that one of its models was used around then. Only "
    "the session's id is sent, never what was sent to the model, nor your key. It is "
    "about one small download a model an hour, never more than 1 MB, and never for "
    "models Chutes serves itself, whose records are megabytes each. What it names is "
    "RedPill's word, matched to the receipt the attested gateway signed.")
E2EE_NOTE = ("End-to-end encrypted: every message is sealed on this machine to a key only "
             "the model's attested enclave holds. nano-gpt relays ciphertext; it sees your "
             "account, the model, timing, sizes and cost, never the text.")


class PrivacyError(Exception):
    """A private request was refused before anything was sent."""


def unsealed_words(text, limit=200):
    """What nano-gpt wrote - its gateway, or Private Mode's relay, which carries what the
    enclave sealed and seals nothing of its own - as an error may quote it: on one line,
    short, and without what a reader cannot see. Such an error is shown in the window
    and the log of what was sent, beside what the model said, and nothing vouches
    for it: a line break, a bidi override, a zero-width or tag character let it pass for
    something else, or say more than it shows. Controls and line separators become
    spaces, format characters (Unicode's Cf) go. Cut before it is cleaned: an error
    body can be large. From DA Toolkit's relay_said (Nov 2026)."""
    kept = []
    for ch in str(text or "")[:4096]:
        category = unicodedata.category(ch)
        if category != "Cf":
            kept.append(" " if category in ("Cc", "Zl", "Zp") else ch)
    return " ".join("".join(kept).split())[:limit]


class ModelRetired(PrivacyError):
    """nano-gpt no longer offers this Private Mode model. Attesting says nothing about
    it - the enclave is Tinfoil's router whatever the model - so without this a retired
    model attested fine and its first message came back as a bare preflight refusal.
    `offered`: the private/ models the relay's list does have, to choose from instead."""

    def __init__(self, model, offered=(), service="nano-gpt's Private Mode"):
        super().__init__(f"{model} is no longer offered by {service}, so nothing was "
                         f"sent to it; choose another private model")
        self.model = model
        self.service = service
        self.offered = [m for m in offered if m != model]


# ---- which models qualify -------------------------------------------------------------

def is_tee(model):
    """A TEE/ model, however it is written ("tee/...", a space before it)."""
    return str(model or "").strip().lower().startswith("tee/")


def is_private_mode(model):
    """A private/ model, however it is written ("Private/...", a space before it): only
    ever sent sealed (sealed.py), and refused by the plain path (ai.chat).

    Told by its exact prefix, a private/ model written another way was no TEE model at
    all to Settings and Privacy Mode, which refused it, and sealed.py refused it as none
    of its own, while the plain path took it for one. Every place asks this now: when in
    doubt, sealed. From DA Assistant's fdf58c2, from DA Vibe Manager and DA Private
    Coder (Nov 2026)."""
    return str(model or "").strip().lower().startswith("private/")


def sealed_only(model):
    """Whether `model` may only ever be sent sealed, as the plain path asks it
    (ai.chat): is_private_mode."""
    return is_private_mode(model)


def searches(model):
    """Whether `model` carries nano-gpt's ":online" suffix, which has it run a web
    search with what is sent - however it is written."""
    return ":online" in str(model or "").lower()


def kind_of(model):
    """TEE, E2EE, or None for a model that runs nowhere in particular."""
    if is_private_mode(model):
        return E2EE
    if is_tee(model):
        return TEE
    return None


def offers_private_mode(api_url):
    try:
        host = urlparse(api_url or "").hostname
    except ValueError:      # "http://[fd00::5", half typed: netguard.problem says why
        return False
    return (host or "").lower() in PRIVATE_MODE_HOSTS


def describe(model):
    """(short label, explanation) for a model's privacy, or ("", "")."""
    kind = kind_of(model)
    if kind == E2EE:
        return "end-to-end encrypted", E2EE_NOTE
    if kind == TEE:
        return "TEE", TEE_NOTE
    return "", ""


_cryptography = None    # cryptography_available()'s answer, once it has been worked out


def cryptography_available():
    """Whether Python's cryptography package can be loaded. Every check of a TEE/
    model's attestation is a signature - Intel's, NVIDIA's, an instance's - so without
    it none of them is attested, and nothing is sent to one. Worked out once: it takes
    a few hundredths of a second the first time, and cannot change without a restart."""
    global _cryptography
    if _cryptography is None:
        try:
            from cryptography import x509  # noqa: F401  - and its compiled bindings
        except Exception:  # an ImportError, or a build for another Python
            _cryptography = False
        else:
            _cryptography = True
    return _cryptography



def problems(api_url, model, wait=True):
    """Why Privacy Mode cannot run with this endpoint and private model, as a
    list of sentences; [] when it can.

    Whether Tinfoil's client can be used takes most of a second to find out
    the first time (sealed.available). wait=False is for the GUI thread: while
    that is not known its sentence is left out."""
    found = []
    insecure = netguard.problem(api_url)
    if insecure:
        found.append(insecure)
    model = (model or "").strip()
    if not model:
        found.append("No private model is set (Settings → AI).")
    elif searches(model):
        found.append(f"{model} asks nano-gpt to search the web for it, which it can only "
                     f"do by reading the request; Privacy Mode never searches. Leave "
                     f"out the \":online\".")
    elif kind_of(model) is None:
        found.append(f"The private model, {model}, runs in no attested enclave: "
                     f"choose a private/ or TEE/ model in Settings → AI.")
    elif is_private_mode(model) and not offers_private_mode(api_url):
        found.append(f"{model} is end-to-end encrypted through nano-gpt, and the "
                     f"endpoint is not nano-gpt's.")
    elif is_private_mode(model):
        from . import sealed
        answer = sealed.available() if wait else sealed.known()
        if answer is not None and not answer[0]:
            found.append(answer[1])
    elif not cryptography_available():
        found.append(f"The cryptography package (python3-cryptography) is not "
                     f"installed, and without it {model} cannot be attested: what a "
                     f"TEE model proves is Intel's and NVIDIA's signatures.")
    return found


# ---- attestation ----------------------------------------------------------------------

@dataclass
class Attestation:
    """What an enclave proved before anything was sent to it."""

    model: str
    kind: str
    # full: everything this app can check was checked and held.
    # partial: nothing failed, but something could not be checked or is not current;
    # `shortfalls` names each in a few words, for the headline.
    level: str = "full"
    detail: str = ""
    summary: str = ""               # one line of `detail`, for the window
    checked_at: float = field(default_factory=time.time)
    shortfalls: list = field(default_factory=list)
    # TEE
    signing_address: str = ""       # the key the model's own quote bound, if one did
    # Every key whose signature on a reply's record counts (lower case addresses): the
    # signing key, or the keys of the keyset the gateway's quote binds. None for a
    # provider whose instances sign no replies, with no gateway attested beside them.
    signers: tuple = ()
    instances: int = 0              # Chutes' instances attested, whose replies are unsigned
    gpu_ok: object = None           # True once NVIDIA's signed verdict held, else None
    gpus: int = 0
    tcb_status: str = ""            # Intel's, when its collateral could be checked
    # What a TEE/ model's check attested (what_was_attested): "gateway", RedPill's
    # gateway, which passes the model's requests on to the machine that runs it;
    # "instances", each instance the provider listed (Chutes); "enclave", the one whose
    # key signs the replies, not shown to be either. "" for an end-to-end encrypted one.
    attested: str = ""
    # Who sealed or attested it (levels.py: "nanogpt-private", "tinfoil", "chutes"; ""
    # for NanoGPT's own, as before).
    service: str = ""
    # E2EE
    enclave: str = ""
    hardware: str = ""
    release: str = ""
    latest_release: str = ""        # set when the enclave runs an older release
    release_checked: bool = True    # False when the latest release could not be read
    # What the sealed client attested (sealed.Verified). Nothing is sealed to it until
    # the session has accepted this attestation and handed it back (_accept).
    proof: object = field(default=None, repr=False, compare=False)
    # The suite a request is sealed with (tinfoil_v3.py: "x25519", nano-gpt's relay's,
    # or "mlkem768-x25519", post-quantum, Tinfoil's own V3); "" for one EHBP does not
    # seal (Chutes').
    sealing: str = ""
    # Until when Tinfoil's V3 attestation vouches for the key, as it says ("2026-12-26
    # 20:19 UTC"); "" for any other.
    holds_until: str = ""

    @property
    def headline(self):
        if self.kind == E2EE:
            # Chutes' is always partial, and says what it lacks.
            if self.shortfalls:
                return f"End-to-end encrypted ({', '.join(self.shortfalls)})"
            return "End-to-end encrypted" + suite_suffix(self.sealing)
        # What was attested, not only that something was: RedPill's gateway is not the
        # machine that runs the model (what_was_attested). From SealedLore (Nov 11 2026).
        what = "TEE gateway attested" if self.attested == "gateway" else "TEE attested"
        if not self.shortfalls:
            return what
        return f"{what} ({', '.join(self.shortfalls)})"

    @property
    def fell_short(self):
        """What the enclave proved less of than it could, in a few words each - all
        that is shown in amber - or [] when it proved everything
        this app can check."""
        found = list(self.shortfalls)
        if self.latest_release:
            found.append(f"an older release than {self.latest_release}")
        elif not self.release_checked:
            # As Intel's or NVIDIA's services out of reach are for a TEE/ model: an
            # enclave on a release long superseded would have passed Strict, green.
            found.append("its release not checked against the latest")
        if self.level != "full" and not found:
            found.append("not everything could be checked")
        return found


# The suites a request is sealed with, by tinfoil_v3.py's names and in its words (held
# equal to them by tests/test_tinfoil_v3.py). Not imported from it: it needs Python 3.11
# (datetime.UTC), as Tinfoil's clients do, and the app itself starts on 3.10 too.
X25519, MLKEM768_X25519 = "x25519", "mlkem768-x25519"
SUITE_WORDS = {MLKEM768_X25519: "ML-KEM-768 with X25519 (post-quantum)",
               X25519: "X25519 (not post-quantum)"}
# How a mark or a headline names it.
SUITE_LABELS = {MLKEM768_X25519: "post-quantum", X25519: "X25519 only"}


def suite_suffix(*suites):
    """" · post-quantum" when every suite named is ML-KEM-768 with X25519, " · X25519
    only" when any is X25519 alone, and "" when none is named (a seal not EHBP's, or one
    from before the suite was recorded)."""
    named = {suite for suite in suites if suite}
    if not named:
        return ""
    if named == {MLKEM768_X25519}:
        return " · " + SUITE_LABELS[MLKEM768_X25519]
    return " · " + SUITE_LABELS.get(X25519) if X25519 in named else ""


def what_was_attested(attestation, clear=True):
    """What a TEE/ attestation that held was of, and what it leaves to someone's word,
    said plainly: by Settings' Check Attestation, in the details of a session
    (PrivacySession.details) and on Help → What Was Sent, and after an answer in Detect
    Chapters. SealedLore's author, Nov 11 2026: "always make clear to the user what is
    actually happening and if it is properly attested or not". Live that day, every model
    RedPill serves was attested as its gateway, which passes each request on to the
    model's own provider (Phala, Fortanix, NEAR AI, 0G, Tinfoil's router or Chutes, by
    RedPill's session records), and a model Chutes serves itself as its instances.

    `clear`: and that the text passes nano-gpt in the clear on the way, for where nothing
    nearby says so. "" for an end-to-end encrypted enclave - the one that opens the
    request - and for an attestation that names nothing (attested ""). From SealedLore
    (9af15c1)."""
    if attestation is not None and attestation.kind == E2EE:
        # Tinfoil's own API and Chutes' end-to-end encryption say what they attested,
        # and what is someone's word (SealedLore's design, e2ee-providers.md 1.5, 2.5).
        # nano-gpt's Private Mode, as before, nothing here: the banner says it.
        if attestation.service == "tinfoil" and attestation.holds_until:
            # Tinfoil's V3 attestation (tinfoil_direct.py).
            when = time.strftime("%Y-%m-%d %H:%M", time.gmtime(attestation.checked_at))
            return (f"Attested: Tinfoil's router enclave at {attestation.enclave}, "
                    f"running tinfoilsh/confidential-model-router {attestation.release}, "
                    f"built from its public source by its release workflow (the build's "
                    f"Sigstore record), measured by {attestation.hardware or 'its hardware'}"
                    f": Tinfoil's V3 attestation, checked on this computer ({when} UTC), "
                    f"holds until {attestation.holds_until}. Your text is sealed on this "
                    f"computer to that enclave's key, "
                    f"{SUITE_WORDS.get(attestation.sealing, attestation.sealing)}, over a "
                    f"connection pinned to its attested TLS key. Tinfoil sees your "
                    f"account, the model, timing, sizes and cost, never the text. That the "
                    f"router hands your request only to attested model enclaves is the "
                    f"router's published code, not checked by this app.")
        if attestation.service == "tinfoil":
            return (f"Attested: Tinfoil's router enclave at {attestation.enclave}, "
                    f"running tinfoilsh/confidential-model-router {attestation.release} "
                    f"(a Sigstore-attested build of its public source), measured by "
                    f"{attestation.hardware or 'its hardware'}, over a connection pinned "
                    f"to its attested TLS key. Your text is sealed on this computer to "
                    f"that enclave's key. Tinfoil sees your account, the model, timing, "
                    f"sizes and cost, never the text. That the router hands your request "
                    f"only to attested model enclaves is the router's published code, "
                    f"not checked by this app.")
        if attestation.service == "chutes":
            count = attestation.instances
            listed = f"each of {count} Chutes instances" if count > 1 else \
                "one Chutes instance"
            return (f"Attested: {listed}, Intel TDX machines run by third-party miners, "
                    f"each quote binding the key a request is sealed to, for our nonce, "
                    f"and each VM image one Chutes publishes (reproducible from "
                    f"chutesai/sek8s). Not attested: the workload that holds the key, "
                    f"which Chutes signs, and whose encryption is a closed binary "
                    f"(chutes-aegis.so). Chutes sees your account, the model, timing, "
                    f"sizes and cost; the miner, ciphertext.")
        return ""
    if attestation is None or attestation.kind != TEE:
        return ""
    tail = (" Your text passes nano-gpt's servers in the clear on the way; a private/ "
            "model is end-to-end encrypted instead." if clear else "")
    if attestation.attested == "gateway":
        return ("Attested: RedPill's TEE gateway, which passes this model's requests on "
                "to the machine that runs it. That machine is not attested by this app: "
                "that it is a verified TEE is the gateway's word, in each reply's signed "
                "receipt." + tail)
    if attestation.attested == "instances":
        count = attestation.instances
        listed = f"each of the {count} instances" if count > 1 else "the instance"
        said = (f"Attested: {listed} this model's provider listed. They sign no replies, "
                f"so nothing shows which machine answered a request: nano-gpt routes each "
                f"one, and a model may be served elsewhere when its provider is busy.")
        if attestation.signers:
            said += (" RedPill's gateway, attested too, answers it now and then and passes "
                     "the request on to a host of its own: such a reply is checked against "
                     "the gateway's keys, and that host is the gateway's word.")
        return said + tail
    if attestation.attested == "enclave":
        return ("Attested: the enclave whose key signs this model's replies. Whether that "
                "machine runs the model itself or passes requests on is not shown." + tail)
    return ""


# What each way an attestation can fall short costs, in a sentence or two (shortfall_tips):
# the tooltip of an attestation that proved less than it could, wherever it is shown. Every
# DA app gives each shortfall the same meaning and says what it costs (the DA apps' security
# standard, Nov 2026); the words are SealedLore's SHORTFALL_TIPS, by this app's names.
SHORTFALL_TIPS = {
    GATEWAY_SHORTFALL: (
        "RedPill's gateway, not the model's host: what is attested is RedPill's TEE gateway, "
        "which passes each request on to the machine that runs the model. That machine is "
        "not attested by this app: that it is a verified TEE is the gateway's word, in each "
        "reply's signed receipt. For an enclave attested itself, end to end, use a private/ "
        "model."),
    GATEWAY_UNCHECKED: (
        "RedPill's gateway unchecked: nano-gpt gave no report of the gateway just now (a "
        "rate limit, an outage, or an answer in no shape this app reads, not that the "
        "gateway does not serve this model), and the gateway answers some of this "
        "provider's models now and then: a reply it answers cannot be checked. Attesting "
        "again may find it."),
    RECEIPT_KEYS_LOOSE: (
        "Receipt keys not in the quote: nano-gpt had no gateway report for this model, so "
        "the hardware's quote binds the key that signs each reply's record, not the key of "
        "the gateway's receipts, and a receipt's word that the model was verified rests on "
        "nano-gpt's relay."),
    "receipt keys expired": (
        "Receipt keys expired: the gateway's keyset names no time its keys hold until that "
        "this app can read, so its receipts are not read. (Keys past their time are "
        "refused.)"),
    "no GPU evidence": (
        "No GPU evidence: none was offered, so no GPU was checked. For a model attested "
        "through RedPill's gateway, each reply's receipt carries the gateway's word that "
        "the model was verified."),
    GPUS_LOOSE: (
        "GPUs not tied to the quote: NVIDIA vouches for these GPUs, for this check, but the "
        "attested machine's quote does not commit to their evidence, so they may be "
        "another machine's (the one running the model, say), passed on."),
    "GPUs unverified": "GPUs unverified: NVIDIA's attestation service could not be reached.",
    WORKLOAD_UNMEASURED: (
        "The workload holding the key unmeasured: the program inside each Chutes instance "
        "that makes, binds and uses the encryption key (Chutes' aegis library, "
        "chutes-aegis.so, a closed binary) is admitted to the machine by Chutes' "
        "signature, not measured. So that only the model reads your text rests on "
        "software Chutes signs: Chutes, as its signer, could run one that gives the key "
        "away. This is why Chutes' end-to-end encryption is always partial."),
    MEASUREMENTS_LISTED: (
        "Measurements from Chutes' own list: each instance's VM image is held to the "
        "measurements Chutes publishes, which can be rebuilt from its public source "
        "(chutesai/sek8s) but were not rebuilt here."),
    KEY_BINDING_UNCHECKED: (
        "The key binding unchecked: without a Chutes key, Chutes does not say which key "
        "each instance would be sent to, so that its quote binds it was not checked. "
        "Nothing is ever sealed to what such a check found."),
    "NVIDIA signature unchecked": (
        "NVIDIA signature unchecked: NVIDIA's keys could not be fetched to check its "
        "verdict, so only what the verdict says of itself was held to (its nonce, its "
        "time, each GPU's result)."),
    "Intel TCB unchecked": (
        "Intel TCB unchecked: Intel's revocation lists and ratings could not be fetched, "
        "so whether the machine is revoked or out of date was not checked."),
    "its release not checked against the latest": (
        "Release not checked: the latest release of the enclave's software could not be "
        "looked up, so an enclave on a release long superseded would read the same."),
    "not everything could be checked": (
        "Not everything could be checked: the attestation did not say what it lacked."),
}


def shortfall_tips(attestation):
    """A sentence for each way `attestation` proved less than it could (fell_short),
    saying what it costs: for a tooltip, as plain text. [] when it proved everything."""
    tips = []
    for what in getattr(attestation, "fell_short", None) or []:
        tip = SHORTFALL_TIPS.get(what)
        if tip is None and what.startswith("Intel TCB "):
            tip = (f"{what}: Intel rates the machine below up to date, so a fix Intel has "
                   f"published may be missing from it.")
        elif tip is None and what.startswith("an older release than "):
            tip = (f"An older release: the enclave runs a release older than the latest "
                   f"({what[len('an older release than '):]}), whose fixes it may lack.")
        tips.append(tip or what)
    return tips


# The most receipts a session keeps that nobody has taken (PrivacySession.check_reply).
RECEIPTS_KEPT = 64


@dataclass
class Receipt:
    """What was checked about one reply."""

    model: str
    kind: str
    state: str
    detail: str = ""
    # Doubted - its check failed, or Strict found it less than verified: its model is
    # attested again before anything more is sent to it (PrivacySession.check_reply).
    doubted: bool = False
    # Who ran its model, where Settings asked (TeeUpstream, TeeClient.served_by), else None.
    upstream: object = None
    # The suite an end-to-end encrypted request was sealed with (Attestation.sealing).
    sealing: str = ""


def _json(value):
    if isinstance(value, str):
        try:
            return safejson.loads(value)
        except ValueError:
            return None
    return value


def _canonical(value):
    """RFC 8785 JSON, which is this simple for documents of ASCII keys, strings and
    integers (RedPill's keysets and receipts)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode()


def _digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _hex(value):
    if not isinstance(value, str):
        raise ValueError("not hex")
    return bytes.fromhex(value.removeprefix("0x"))


def _keyset_of(body):
    """RedPill's aci/1 `workload_keyset`, as nano-gpt relays it, or None."""
    report = body.get("attestation")
    keyset = report.get("workload_keyset") if isinstance(report, dict) else None
    return keyset if isinstance(keyset, dict) else None


def _statement(keyset, nonce):
    """The report data RedPill's quote holds for a keyset and a nonce: the SHA-256 of
    its attestation statement, zero padded (its verifier's computeReportData, read Nov
    2026)."""
    statement = (f'{{"keyset_digest":"{_digest(_canonical(keyset))}","nonce":"{nonce}",'
                 f'"purpose":"aci.report_data.v1"}}').encode()
    return hashlib.sha256(statement).digest() + bytes(32)


def _holds_key(keyset, address):
    """Whether the keyset lists the secp256k1 key whose address is `address`: the
    gateway's e2ee key is the one it signs reply records with (live, Nov 2026)."""
    return any(_address_of_public(entry.get("public_key")) == address.lower()
               for entry in keyset.get("e2ee_public_keys") or []
               if isinstance(entry, dict))


def _address_of_public(value):
    """The address of an uncompressed secp256k1 public key (04...), lower case."""
    try:
        key = _hex(value)
    except ValueError:
        return None
    if len(key) != 65 or key[0] != 4:
        return None
    return "0x" + keccak256(key[1:])[-20:].hex()


def _decodes_to(value, raw):
    """Whether `value` is base64 for exactly the bytes `raw`."""
    try:
        return base64.b64decode(value) == raw
    except (TypeError, ValueError, binascii.Error):
        return False


def _jwt_claims(value):
    """Every JWT's payload found in a JSON value, in order."""
    found = []
    if isinstance(value, str) and value.count(".") == 2:
        part = value.split(".")[1]
        try:
            claims = safejson.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        except (ValueError, binascii.Error):
            return found
        if isinstance(claims, dict):
            found.append(claims)
    elif isinstance(value, list):
        for item in value:
            found.extend(_jwt_claims(item))
    elif isinstance(value, dict):
        for item in value.values():
            found.extend(_jwt_claims(item))
    return found


def api_base(api_url):
    """The API root the chat endpoint hangs from: .../api/v1 for .../api/v1/chat/completions."""
    parsed = urlparse(api_url)
    path = parsed.path
    for suffix in ("/chat/completions", "/completions", "/responses"):
        if path.endswith(suffix):
            path = path[: -len(suffix)]
            break
    return f"{parsed.scheme}://{parsed.netloc}{path.rstrip('/')}"


def _bases(api_url):
    """Where the TEE endpoints may live: nano-gpt's docs give the path three ways."""
    parsed = urlparse(api_url)
    root = f"{parsed.scheme}://{parsed.netloc}"
    return list(dict.fromkeys([api_base(api_url), f"{root}/api/v1", f"{root}/v1"]))


def _error_text(response):
    """The provider's message from an error response, or "" (see unsealed_words)."""
    try:
        body = response.json()
    except ValueError:
        return unsealed_words(getattr(response, "text", ""))
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            error = error.get("message")
        return unsealed_words(error or body.get("message") or "")
    return ""


def _unchecked_without_cryptography(model):
    return (f"{model}'s attestation cannot be checked without Python's cryptography "
            f"package (python3-cryptography), which is not installed: what it proves is "
            f"Intel's and NVIDIA's signatures")


def _instance_verifier():
    """verify(certificate DER, body, signature) -> sha256 of the certificate's public
    key when its signature over body holds, else None. Raises ImportError without the
    cryptography package, before any evidence is looked at."""
    import hashlib

    from cryptography import x509
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, padding, rsa
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    def verify(certificate, body, signature):
        try:
            key = x509.load_der_x509_certificate(certificate).public_key()
            if isinstance(key, rsa.RSAPublicKey):
                key.verify(signature, body, padding.PKCS1v15(), hashes.SHA256())
            elif isinstance(key, ec.EllipticCurvePublicKey):
                key.verify(signature, body, ec.ECDSA(hashes.SHA256()))
            else:
                return None
        except (InvalidSignature, ValueError):
            return None
        return hashlib.sha256(key.public_bytes(
            Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).digest()

    return verify


class _Checks:
    """What one attestation's checks found, gathered across quotes and instances."""

    def __init__(self, *notes):
        self.notes = list(notes)
        self.shortfalls = []
        self.status = ""
        self.quotes = 0              # quotes Intel's checks were run on
        # One instance's quote, as _check_instance read it (QuoteFacts; not merged).
        self.quote = None
        self.gpus = 0
        self.summary_gpu = set()

    def note(self, *notes):
        for note in notes:
            if note not in self.notes:
                self.notes.append(note)

    def fall_short(self, what):
        if what not in self.shortfalls:
            self.shortfalls.append(what)

    def tcb(self, status):
        """Keep the worst Intel TCB status seen."""
        def rank(value):
            return dcap.STATUSES.index(value) if value in dcap.STATUSES else len(dcap.STATUSES)
        if status and (not self.status or rank(status) > rank(self.status)):
            self.status = status

    def merge(self, other):
        self.note(*other.notes)
        for what in other.shortfalls:
            self.fall_short(what)
        self.tcb(other.status)
        self.quotes += other.quotes
        self.gpus += other.gpus
        self.summary_gpu |= other.summary_gpu

    def attestation(self, model, bound, signing_address="", signers=(), instances=0,
                    attested="enclave"):
        if self.quotes:
            summary = [f"Intel quote{'s' if self.quotes != 1 else ''} verified, "
                       f"TCB {self.status or 'unchecked'}"]
        else:
            summary = ["Intel quote unchecked"]
        if self.gpus:
            summary.append(f"NVIDIA verified {self.gpus} GPU{'s' if self.gpus != 1 else ''}")
        else:
            summary += sorted(self.summary_gpu)[:1]
        return Attestation(model=model, kind=TEE,
                           level="partial" if self.shortfalls else "full",
                           detail="; ".join(self.notes), shortfalls=self.shortfalls,
                           summary="; ".join(summary + [bound]),
                           signing_address=signing_address,
                           signers=tuple(sorted(signers)), instances=instances,
                           gpu_ok=True if self.gpus else None, gpus=self.gpus,
                           tcb_status=self.status, attested=attested)


@dataclass(frozen=True)
class QuoteFacts:
    """What an instance's quote holds that the checks here do not judge: its report data
    (all 64 bytes, from the quote's own bytes) and its MRTD and RTMR0-3, for a client that
    checks them too (chutes.py: the first half binds its encryption key; the registers
    are held to the sets Chutes publishes). From SealedLore (tee.py)."""

    report_data: bytes
    mrtd: bytes
    rtmrs: tuple

    @classmethod
    def of(cls, quote):
        # The TD report body's fields (Intel TDX, a version 4 quote): MRTD at 136,
        # RTMR0-3 at 328, 376, 424 and 472, 48 bytes each.
        body = quote.body
        return cls(report_data=quote.report_data, mrtd=body[136:184],
                   rtmrs=(body[328:376], body[376:424], body[424:472], body[472:520]))


@dataclass(frozen=True)
class _Gateway:
    """RedPill's gateway, attested for our nonce (TeeClient._attest_gateway)."""

    keyset: dict
    # The addresses of the secp256k1 keys its keyset lists: those that sign each reply's
    # record (the gateway's e2ee keys, live Nov 2026), lower case.
    signers: frozenset
    check: _Checks


@dataclass(frozen=True)
class TeeUpstream:
    """Who ran a TEE/ reply's model, by RedPill's record of its gateway's session with
    that machine (TeeClient.served_by; Settings > Privacy, "Name the provider behind
    each TEE reply", off by default). The record is RedPill's word, pinned by the receipt
    the attested gateway signed; nothing in it is checked by this app."""

    # RedPill's name for the provider ("tinfoil", "phala-244"); "" when the lookup was
    # made and named none, `note` saying why.
    name: str = ""
    # The verifier RedPill's gateway checked that machine with, what it vouched for
    # ("model_instance", "router", "near-ai-gateway"), and what RedPill says of its GPUs
    # ("asserted": none attached is outside its attestation; "refuted"; "unknown").
    verifier: str = ""
    scope: str = ""
    gpus: str = ""
    # The model id the receipt names upstream ("gemma4-31b").
    model: str = ""
    note: str = ""


@dataclass(frozen=True)
class ReplyCheck:
    """What TeeClient.check found of a reply: its state (VERIFIED, SIGNED, FAILED or
    UNCHECKED) and the sentence saying why, as check_reply gives them, and who ran its
    model, when asked to look (`upstream`, a TeeUpstream, else None)."""

    state: str
    detail: str
    upstream: object = None


@dataclass(frozen=True)
class _Record:
    """What a session record says, read once (_session_record)."""

    name: str
    verifier: str
    scope: str
    gpus: str
    established: int
    expires: int


def upstream_label(upstream):
    """The provider as a reply's mark names it: "Tinfoil" for "tinfoil", "Phala" for
    "phala-244", else as RedPill writes it."""
    name = upstream.name
    return _UPSTREAM_LABELS.get(re.sub(r"-\d+$", "", name), name)


def upstream_words(upstream):
    """A reply's provider, said plainly, for its mark's tooltip: whose word it is, and
    what it does not prove."""
    if not upstream.name:
        return f"The provider that ran it was not named: {upstream.note}."
    scope = upstream.scope
    what = ("the machine that ran the model" if scope == "model_instance"
            else "its router, which passes requests on to the model" if scope == "router"
            else "its gateway, which passes requests on to the model" if "gateway" in scope
            else "it")
    gpus = {
        "asserted": "RedPill's verifier found no GPU or NVSwitch on it outside its attestation",
        "refuted": "RedPill's record says a GPU or NVSwitch on it is not attested",
        "unknown": "RedPill's record does not say whether every GPU on it is attested",
    }.get(upstream.gpus, "")
    model = f" (as {upstream.model})" if upstream.model else ""
    return (f"Run by {upstream_label(upstream)}{model}: RedPill's record of its gateway's "
            f"session says its verifier ({upstream.verifier or 'unnamed'}) checked {what}"
            + (f"; {gpus}" if gpus else "")
            + ". That is RedPill's word, fetched from api.redpill.ai and matched to the "
              "receipt the attested gateway signed; this app does not check that machine.")


def _int(value):
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _session_record(session, session_id):
    """RedPill's record of one session, read once a process: from api.redpill.ai, with
    no key, through `session` (netguard's: https only, its redirect rules and the proxy
    every request takes), at most SESSION_RECORD_MAX_BYTES a piece at a time, and kept
    only if its sha256 is the id the receipt named. Raises PrivacyError, in words a
    tooltip can carry, for whatever kept it from being read. From SealedLore (44e145d)."""
    with _records_lock:
        if session_id in _records:
            return _records[session_id]
    try:
        response = session.get(SESSION_RECORDS + session_id, timeout=TIMEOUT_SECONDS,
                               stream=True)
    except netguard.RequestError as e:
        # netguard's refusals among them: a redirect it would not follow, an
        # environment's proxy that cannot be used.
        raise PrivacyError(f"api.redpill.ai could not be reached ({type(e).__name__})")
    body = bytearray()
    try:
        if response.status_code != 200:
            raise PrivacyError(f"api.redpill.ai answered HTTP {response.status_code}")
        length = str(response.headers.get("content-length") or "")
        if length.isdigit() and int(length) > SESSION_RECORD_MAX_BYTES:
            raise PrivacyError(f"its record is {int(length) // 1000:,} KB, more than is "
                               f"read for one reply")
        for chunk in response.iter_content(chunk_size=65536):
            body += chunk
            if len(body) > SESSION_RECORD_MAX_BYTES:
                raise PrivacyError("its record is more than is read for one reply")
    except netguard.RequestError as e:
        raise PrivacyError(f"api.redpill.ai could not be reached ({type(e).__name__})")
    finally:
        response.close()
    try:
        record = safejson.loads(bytes(body))
        named = (isinstance(record, dict)
                 and hashlib.sha256(_canonical(record)).hexdigest() == session_id)
    except (ValueError, TypeError, RecursionError):
        # Nested past what Python reads, too: a record never fails the reply's check.
        raise PrivacyError("RedPill's record could not be read")
    if not named:
        raise PrivacyError("the record api.redpill.ai sent is not the one the receipt names")
    claims = record.get("claims") if isinstance(record.get("claims"), dict) else {}
    extra = claims.get("extra") if isinstance(claims.get("extra"), dict) else {}
    # That no GPU or NVSwitch on it is outside its attestation; gateways before RedPill
    # renamed it call it gpu_attested.
    gpus = claims.get("no_unattested_accelerators", claims.get("gpu_attested"))
    gpus = gpus if isinstance(gpus, dict) else {}
    found = _Record(
        name=unsealed_words(record.get("upstream_name") or "", 60),
        verifier=unsealed_words(record.get("verifier_id") or "", 80),
        scope=unsealed_words(extra.get("evidence_scope") or extra.get("trust_boundary")
                             or "", 40),
        gpus=unsealed_words(gpus.get("status") or "", 20),
        established=_int(record.get("established_at")) or 0,
        expires=_int(record.get("expires_at")) or 0)
    with _records_lock:
        while len(_records) >= SESSION_RECORDS_KEPT:
            _records.pop(next(iter(_records)))
        _records[session_id] = found
    return found


class TeeClient:
    """Attestation and reply signatures for one TEE/ model."""

    def __init__(self, api_url, api_key, model, session=None, intel=None, nvidia=None,
                 wall=time.time):
        # https, or this machine's own network: the key goes there; and a key no header
        # can carry is sent nowhere. Refused as the client is made, as DA Toolkit's is.
        refused = netguard.problem(api_url) or netguard.key_problem(
            api_key, urlparse(str(api_url or "")).hostname or "the provider")
        if refused:
            raise PrivacyError(refused)
        self.api_url = api_url
        self.api_key = api_key
        self.model = model
        # netguard's, following a redirect only where the request could have been sent in
        # the first place, never from https to plain http: for the public fetches made
        # with it (Intel's, NVIDIA's, RedPill's records), which carry no key. nano-gpt's
        # own, which carry the key, follow none (_get).
        self.session = session or netguard.Session(follow=True)
        self.signing_address = None
        # Who may sign a reply's record: the attested signing key, or every key of the
        # keyset the gateway's quote binds (lower case addresses).
        self.signers = frozenset()
        # Attested by its instances (Chutes), whose replies carry no record.
        self.instances = False
        # Attested through the gateway alone (_attest_gateway_alone): a reply is verified
        # only with a receipt that holds, the gateway's word that the model's own enclave
        # answered it. From SealedLore (Nov 11 2026).
        self.receipt_required = False
        # The gateway's receipt keys, when tied to the attested quote (_take_keyset).
        self.keyset = None
        self.keyset_digest = None
        self._base = None
        # The two verifiers, replaceable so tests can stand in for Intel and NVIDIA.
        # Intel's and NVIDIA's own fetches are given what is left of the attestation's
        # time (_deadline), so none outlasts its ATTEMPT_SECONDS.
        self._intel = intel or (
            lambda raw, session: dcap.verify(raw, session, deadline=self._deadline))
        self._nvidia = nvidia or (
            lambda answer, nonce, session: nras.verify(answer, nonce, session,
                                                       deadline=self._deadline))
        # The time of day, which receipts are dated in (`served_at`, Unix seconds):
        # replaceable for tests.
        self._wall = wall
        # When the attestation under way must be over (time.monotonic; ATTEMPT_SECONDS),
        # else None.
        self._deadline = None

    def _late(self):
        return PrivacyError(f"{self.model}'s attestation was not done within "
                            f"{ATTEMPT_SECONDS / 60:g} minutes, and was given up; this "
                            f"may pass if tried again")

    def _left(self, wanted=TIMEOUT_SECONDS):
        """How long a request of the attestation under way may wait: `wanted`, or what is
        left of ATTEMPT_SECONDS when that is less. Refuses once it has passed: asked
        before each request, and before Intel's and NVIDIA's checks. Outside an
        attestation (a reply's check), `wanted`. From DA Toolkit."""
        if self._deadline is None:
            return wanted
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise self._late()
        return min(wanted, left)

    def _get(self, path, params, route=None, timeout=TIMEOUT_SECONDS):
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        if route:
            # nano-gpt names a route on a reply now and then: the lookup of its record
            # names it too (check_reply). Not the attestation: see attest().
            headers["X-TEE-Verification-Route"] = route
        last, last_status = "", None
        for base in [self._base] if self._base else _bases(self.api_url):
            # Of an attestation: each address waits only for what is left of its time.
            wait = self._left(timeout)
            try:
                # No redirect is followed with the key: it would re-send the request
                # wherever it pointed (netguard.redirected).
                response = self.session.get(f"{base}{path}", params=params,
                                            headers=headers, timeout=wait,
                                            allow_redirects=False)
            except netguard.RequestError as e:
                last, last_status = str(e), None
                continue
            if 300 <= response.status_code < 400:
                location = response.headers.get("location")
                error = PrivacyError(netguard.redirected(
                    f"{base}{path}", urljoin(f"{base}{path}", location) if location else "",
                    response.status_code))
                error.status_code = response.status_code
                error.reason = ""
                error.redirected = True
                raise error
            if response.status_code == 404:
                last, last_status = f"{base}{path}: 404", 404
                continue
            if response.status_code >= 400:
                # nano-gpt's own words, when it gives any: "Unable to reach RedPill
                # attestation service" says far more than a status code.
                reason = _error_text(response)
                error = PrivacyError(f"nano-gpt answered HTTP {response.status_code}"
                                     + (f": {reason}" if reason else ""))
                error.status_code = response.status_code
                error.reason = reason
                raise error
            try:
                body = response.json()
            except ValueError:
                raise PrivacyError(f"{base}{path} returned a non-JSON body")
            if not isinstance(body, dict):
                raise PrivacyError(f"{base}{path} returned {type(body).__name__}")
            self._base = base
            return body
        error = PrivacyError(f"no TEE endpoint answered ({last})")
        error.status_code = last_status         # 404 when that was the last answer
        error.reason = ""
        raise error

    def attest(self):
        """Check the enclave now, with a fresh nonce.

        nano-gpt's TEE/ models come from more than one provider, and they attest in
        two shapes (both measured live, Sept 2026):

          aci/1          one enclave, whose TDX quote binds its reply-signing key and
                         our nonce, with GPU evidence made with our nonce;
          per instance   a list of instances (Chutes: TEE/kimi-k3, TEE/qwen3.5-27b,
                         ...), each quote binding that instance's own key, which signs
                         a body carrying our nonce, the quote and the GPU evidence.

        Refuses - PrivacyError, and nothing is sent - when an enclave cannot be
        trusted: no attestation, a quote that does not bind our nonce (directly, or by
        a key the quote binds), a quote Intel's chain does not vouch for (forged,
        revoked, a debug TD, a TCB Intel has revoked or never listed), GPU evidence
        whose NVIDIA verdict is unsigned, stale, for another nonce or negative, or - in
        the per-instance shape - any instance that failed to attest, since a request
        could be routed to it. And without the `cryptography` package, always: every one
        of those checks is a signature, and a quote whose signatures go unchecked is
        bytes anyone could have written.

        What merely could not be checked - Intel's collateral or NVIDIA's service out of
        reach, no GPU evidence offered - or is not current (any Intel TCB status but
        UpToDate) makes the attestation partial, and the headline names it.

        Beside the model's own report, RedPill's gateway's is asked for, with a nonce of
        its own (_attest_gateway, Nov 10 2026). Where it binds the gateway's keys to that
        nonce, they are the ones a reply's record and receipt are checked against: a
        signing key among them binds the receipt keys too; a model whose own report is
        relayed for a nonce not ours, or timed out twice over, is attested through the
        gateway that answers it (_attest_gateway_alone); and a reply RedPill answers for
        a model Chutes serves first is checked against them. One in RedPill's shape for
        another nonce refuses the model; none - Chutes or Tinfoil alone, an outage -
        leaves things as they were, but for a model Chutes serves (GATEWAY_UNCHECKED).

        Stricter than SealedLore, the gateway stands in only in those two cases: the
        model's own report relayed by RedPill for a nonce not ours, or a 504 still a 504
        when asked again. Any other failure of it refuses as before - a 429, a 400, a
        502 or 503, the network, a body holding nothing to check: live (Nov 10 2026),
        nano-gpt rate-limited the report of TEE/glm-5.2, which Chutes answers first, and
        attested through the gateway it would have been sent to Chutes' instances with
        none of them attested.

        Neither report is asked with the route a reply named (X-TEE-Verification-Route),
        as SealedLore's are not: an attestation is made before anything is sent, for
        whatever answers the next request, not for the backend one earlier reply came
        from - and a route expires after an hour, when nano-gpt answers an attestation
        naming it with a 400, which reads as a model that offers none.

        Stricter than StoryLoom, which reads these verdicts without checking their
        signatures: a nonce or a verdict that merely comes back in JSON proves nothing,
        since anything can echo a string.

        The whole of it is given ATTEMPT_SECONDS (_left). And evidence that is not in the
        shape it should be - a list where an object belongs, a key that is not hex, JSON
        nested past reading - refuses like any other that does not hold, as a
        PrivacyError saying it could not be read, the error it raised its cause: as DA
        Toolkit's TeeClient.attest (Nov 2026), where the conversation's session turned
        it into a refusal but nothing else that attests did.
        """
        self._deadline = time.monotonic() + ATTEMPT_SECONDS
        try:
            return self._attest()
        except PrivacyError:
            raise
        except netguard.RequestError as e:
            # netguard's refusals among them: an environment's proxy that cannot be used.
            raise PrivacyError(f"{self.model}'s attestation could not be fetched: "
                               f"{unsealed_words(e, 300)}") from e
        except Exception as e:      # whatever reading the evidence raised: refused
            raise PrivacyError(f"{self.model}'s attestation could not be read: what its "
                               f"provider sent is not in the shape it should be "
                               f"({type(e).__name__})") from e
        finally:
            self._deadline = None

    def _attest(self):
        """attest()'s checks, in their order."""
        # What only the gateway alone stands for, set again if it does this time.
        self.receipt_required = False
        # The two reports at once, each for a nonce of its own: one after the other, a
        # model was waited for twice (until Dec 2026). What they are held to is as it was,
        # and the gateway's is judged first.
        gateways = _alongside(self._attest_gateway, "attest-gateway")
        timed_out = None
        try:
            body, nonce = self._fetch_attestation()
        except PrivacyError as e:
            # Live (Nov 10 2026, TEE/qwen3.6-27b): "RedPill attestation service took too
            # long to respond", a 504 still after it was asked again (_fetch_attestation).
            # Any other failure refuses, gateway or none: see above.
            if getattr(e, "status_code", None) != 504:
                raise self._refused(e)
            timed_out = e
        gateway, unheard = gateways(self._left(ATTEMPT_SECONDS), self._late)
        if timed_out is not None:
            if gateway is None:
                raise self._refused(timed_out)
            return self._attest_gateway_alone(gateway, "its own attestation timed out")
        if isinstance(body.get("evidence"), list):
            return self._attest_instances(body, nonce, gateway, unheard)
        if isinstance(body.get("all_attestations"), list) and "signing_address" not in body:
            # RedPill relaying Chutes (live, Sept 2026: TEE/glm-5.1, TEE/qwen3.5-27b,
            # TEE/qwen3.5-397b-a17b; Nov 10 2026: TEE/deepseek-v3.2). The quotes are made
            # for a nonce the relay chose - not ours, and not derived from it - and
            # nothing signed ties them to ours, so they would read the same if replayed
            # from any earlier day. The gateway that answers, attested for our nonce,
            # can stand in (_attest_gateway_alone).
            if gateway is not None:
                return self._attest_gateway_alone(gateway, "its upstream's evidence was "
                                                           "relayed for a nonce not ours")
            relayed = body.get("nonce")
            why = ("made for a nonce the relay chose, not ours" if relayed != nonce
                   else "carries no binding of our nonce this app can check")
            raise PrivacyError(f"{self.model}'s attestation, relayed by its provider "
                               f"({unsealed_words(body.get('attestation_type'), 40) or 'unnamed'}"
                               f"), was {why}, "
                               f"so it cannot show the enclave is live for this request")
        if body.get("signing_address") or body.get("intel_quote"):
            return self._attest_signing_key(body, nonce, gateway)
        if body.get("error"):
            raise PrivacyError(f"nano-gpt could not attest {self.model}: "
                               f"{unsealed_words(body['error'])}")
        raise PrivacyError(f"{self.model}'s attestation is in a shape this app does not "
                           f"recognise (it holds "
                           f"{unsealed_words(', '.join(sorted(body))) or 'nothing'})")

    def _fetch_attestation(self, aci=False):
        """nano-gpt's attestation for a fresh nonce, and the nonce: the model's own, or
        with `aci` the gateway's. A 504 - the provider's evidence took too long,
        `tee_attestation_upstream_timeout` - is asked once more with a new nonce, as
        nano-gpt says to (Nov 10 2026). From SealedLore."""
        for attempt in range(2):
            nonce = secrets.token_hex(32)
            params = {"model": self.model, "nonce": nonce}
            if aci:
                params["report"] = "aci"
            try:
                body = self._get("/tee/attestation", params,
                                 timeout=ATTESTATION_TIMEOUT_SECONDS)
            except PrivacyError as e:
                if getattr(e, "status_code", None) == 504 and not attempt:
                    continue
                raise
            return body, nonce
        raise AssertionError("unreachable")

    def _refused(self, e):
        """Why the model's attestation could not be had (`e`, from _get), as a refusal."""
        status = getattr(e, "status_code", None)
        if status == 400:
            # Live (Sept 2026): the Tinfoil-hosted TEE/ models offer no attestation
            # here - nano-gpt says fresh attestation for them only comes through
            # Tinfoil's own flow, which is the one their private/ twins use.
            reason = getattr(e, "reason", "")
            hint = ("; its end-to-end encrypted private/ version, where nano-gpt "
                    "offers one, is attested that way" if "tinfoil" in reason.lower()
                    else "")
            return PrivacyError(f"{self.model} offers no attestation"
                                + (f" (nano-gpt: {reason})" if reason else "") + hint)
        # 429 too: live, nano-gpt answers "Unable to reach Chutes TEE evidence
        # service" with it, and the same request passed a minute later.
        if status is not None and (status >= 500 or status == 429):
            return PrivacyError(f"nano-gpt could not fetch {self.model}'s attestation "
                                f"just now ({e}); this is on the provider's side, and "
                                f"may pass if tried again")
        return e

    def _attest_gateway(self):
        """(gateway, unheard): RedPill's gateway, attested for our nonce (`report=aci`,
        nano-gpt, Nov 10 2026), or None where nano-gpt has no such report - a model only
        Chutes or Tinfoil serves (HTTP 400), an outage, or another shape - and then, but
        for a 400, why not (`unheard`, else "").

        Its body is aci/1: `attestation.workload_keyset`, and the TDX quote in
        `attestation.evidence.quote`. The quote's report data, read from its own bytes,
        is the SHA-256 of RedPill's attestation statement of that keyset and our nonce,
        zero padded (_statement): the hardware binds the receipt key and the keys that
        sign each reply's record, which nano-gpt's other report does not (it binds one
        signing key, the keyset published beside it). Every model RedPill serves is
        answered by the same gateway image (SealedLore, live: 14 of 14 quotes alike,
        plain and aci). It carries no GPU evidence.

        Refuses - PrivacyError - a report in RedPill's shape that does not bind our
        nonce, whose quote Intel does not vouch for, or whose keys are past their time.
        What it proves is RedPill's gateway, so it falls short as the gateway always
        does here (GATEWAY_SHORTFALL). From SealedLore (Nov 2026)."""
        try:
            body, nonce = self._fetch_attestation(aci=True)
        except PrivacyError as e:
            # "report=aci is only available for models served through RedPill"
            return None, "" if getattr(e, "status_code", None) == 400 else str(e)
        report = body.get("attestation") if body.get("api_version") == "aci/1" else None
        evidence = report.get("evidence") if isinstance(report, dict) else None
        keyset = report.get("workload_keyset") if isinstance(report, dict) else None
        if not (isinstance(evidence, dict) and isinstance(keyset, dict)
                and evidence.get("quote")):
            return None, "its report was in no shape this app reads"
        try:
            raw = bytes.fromhex(str(evidence["quote"]))
            quote = dcap.parse_quote(raw)
        except (ValueError, dcap.DcapError) as e:
            raise PrivacyError(f"{self.model}'s gateway's Intel TDX quote could not be "
                               f"read ({e})")
        # From the quote's own bytes, never nano-gpt's copy (`report_data`).
        if quote.report_data != _statement(keyset, nonce):
            raise PrivacyError(f"{self.model}'s gateway did not bind its keys to our "
                               f"nonce")
        self._refuse_expired(keyset)
        check = _Checks("the gateway's Intel TDX quote binds its keys to our nonce")
        check.fall_short(GATEWAY_SHORTFALL)
        self._check_quote(raw, check)
        signers = frozenset(filter(None, (_address_of_public(entry.get("public_key"))
                                          for entry in keyset.get("e2ee_public_keys") or []
                                          if isinstance(entry, dict))))
        return _Gateway(keyset=keyset, signers=signers, check=check), ""

    def _refuse_expired(self, keyset):
        """Keys RedPill attests only until a time now past are refused: what was
        attested is keys no longer in force. That time is a whole number of seconds; a
        keyset that names none - or names it as anything else, a bool (which Python
        counts as an integer), a fraction, text - is not used for the receipts, and falls
        short as "receipt keys expired" (_take_keyset): the DA apps' rule (SealedLore
        3.1.0b6, Nov 2026)."""
        expires = keyset.get("not_after") if isinstance(keyset, dict) else None
        if isinstance(expires, int) and not isinstance(expires, bool) \
                and expires < time.time():
            raise PrivacyError(f"{self.model}'s attested keys expired on "
                               f"{time.strftime('%Y-%m-%d', time.gmtime(expires))}")

    def _attest_gateway_alone(self, gateway, why):
        """The gateway, attested for our nonce, stands for a model RedPill answers whose
        own attestation cannot be had or checked (live, Nov 10 2026: TEE/deepseek-v3.2
        and TEE/qwen3.6-27b, relayed for a nonce not ours; TEE/qwen3.6-27b earlier that
        day, a 504 asked again). Its replies are signed by the gateway's bound keys and
        carry its receipts; the model's own enclave and GPUs are then the gateway's word
        in each receipt (`upstream.verified`), not checked here - so it falls short
        twice over: the gateway, and no GPU evidence. And a reply of it is verified only
        with a receipt that holds under the gateway's keys (check_reply): the gateway's
        signature on the record says only that the reply passed through it. From
        SealedLore."""
        check = _Checks(f"{why}: the gateway that answers it is attested instead")
        check.merge(gateway.check)
        check.fall_short("no GPU evidence")
        check.summary_gpu.add("no GPU evidence")
        check.note("its own enclave is not attested here: RedPill's gateway passes each "
                   "request on to the model's host, and each reply's receipt carries the "
                   "gateway's word that its upstream was verified")
        self.signing_address, self.signers, self.instances = None, gateway.signers, False
        self.receipt_required = True
        self._take_keyset(gateway.keyset, "the quote binds its receipt keys", check)
        return check.attestation(self.model, "gateway's keys bound to our nonce",
                                 signers=self.signers, attested="gateway")

    def _attest_signing_key(self, body, nonce, gateway=None):
        """One enclave, its reply-signing key and our nonce in its quote.

        What nano-gpt relays for its TEE/ models in this shape is RedPill's gateway
        (aci/1, "serving": "aggregator"; live, Nov 2026, every one of them, one signing
        key for all), which passes each request on to the model's host. Its quote is the
        gateway's; the GPU evidence is the upstream node's, made with our nonce but not
        bound to that quote; that the model itself runs in an enclave is not in it -
        RedPill says that per reply, in a signed receipt, which check_reply reads where
        nano-gpt passes it on. So such an attestation is partial (GATEWAY_SHORTFALL),
        and Strict refuses it: a private/ model is sealed end to end, to an enclave that
        is attested itself. Keys RedPill attests that have expired are refused. From DA
        Vibe Manager (Nov 2026).

        The quote's report data binds the signing key in one of two ways: as nano-gpt
        serves it, the signing address, zero padding and our nonce; or as RedPill's own
        statement does, the gateway's keyset - the signing key among its keys - and our
        nonce (_statement). The first binds the key that signs each reply's record and
        not the receipt keys beside it, which are only published with it: it is
        partial for that too (RECEIPT_KEYS_LOOSE), keyset or none, so that leaving the
        keyset out never reads better than sending it loose. The keyset is kept for the
        replies' receipts either way it is tied (_take_keyset). From SealedLore (Nov
        2026).

        Unless the gateway's own report (`gateway`, _attest_gateway) binds a keyset the
        signing key is in: the receipt keys are then the hardware's too, and a reply's
        record is checked against every key that keyset holds (live, Nov 10 2026: every
        signing key was one of the gateway's two). A gateway whose keys do not hold the
        signing key counts for nothing here.
        """
        address = body.get("signing_address")
        address = address if isinstance(address, str) and address.startswith("0x") else None
        if address is None:
            raise PrivacyError(f"{self.model}'s attestation named no signing key")
        try:
            raw = bytes.fromhex(str(body.get("intel_quote") or ""))
            quote = dcap.parse_quote(raw)
        except (ValueError, dcap.DcapError) as e:
            raise PrivacyError(f"{self.model}'s Intel TDX quote could not be read ({e})")
        # Read from the quote's own bytes - the part Intel's chain signs - rather than
        # from nano-gpt's JSON copy of it.
        report_data = quote.report_data
        keyset = _keyset_of(body)
        holds = keyset is not None and _holds_key(keyset, address)
        signers = frozenset({address.lower()})
        through_gateway = False
        # The machine whose key signs the replies: RedPill's gateway where the key is one
        # of the gateway's own (its keyset) or the report says it is RedPill's gateway,
        # else not known to be (what_was_attested).
        attested = "enclave"
        if report_data[:20] == bytes.fromhex(address[2:]) and not any(report_data[20:32]) \
                and report_data[32:] == bytes.fromhex(nonce):
            check = _Checks("the Intel TDX quote binds the signing key to our nonce")
            bound = "signing key bound to our nonce"
            if gateway is not None and address.lower() in gateway.signers:
                # The gateway's report binds the keyset this key is in: the receipt key
                # is the hardware's too, and its other keys sign records as this one does.
                check.merge(gateway.check)
                self._refuse_expired(keyset)        # the one published beside it, too
                keyset, signers, through_gateway = gateway.keyset, gateway.signers, True
                tie = ("the gateway's quote binds its receipt keys, the signing key among "
                       "them")
                loose, bound = False, "signing key and gateway's keys bound to our nonce"
            else:
                tie = ("its receipt keys are published beside the attested signing key"
                       if holds else "")
                loose = True
                if gateway is not None:
                    check.note("the gateway's attested keys do not include the signing "
                               "key")
        elif holds and report_data == _statement(keyset, nonce):
            check = _Checks("the Intel TDX quote binds the gateway's keys, its signing key "
                            "among them, to our nonce")
            tie = "the quote binds its receipt keys"
            loose, bound = False, "gateway's keys bound to our nonce"
            attested = "gateway"
        else:
            raise PrivacyError(f"{self.model}'s attestation did not bind its signing key "
                               f"to our nonce")
        self._refuse_expired(keyset)
        serving = body.get("service_capabilities")
        if through_gateway or body.get("api_version") == "aci/1" or (
                isinstance(serving, dict) and serving.get("serving") == "aggregator"):
            check.fall_short(GATEWAY_SHORTFALL)
            check.note("this is RedPill's gateway, which passes each request on to the "
                       "model's host: the gateway's quote and the GPUs' evidence are "
                       "checked, not that the model itself runs in an enclave")
            attested = "gateway"
        if loose:
            check.fall_short(RECEIPT_KEYS_LOOSE)
            check.note("the quote binds the key that signs each reply's record, not the "
                       "gateway's receipt keys")
        self._check_quote(raw, check)
        payload = _json(body.get("nvidia_payload"))
        if isinstance(payload, dict):
            # Sent to NVIDIA with our nonce, whatever nano-gpt's copy names, so that its
            # service holds the evidence to that nonce itself: evidence from an earlier
            # request, passed on with the nonce it was made for, would otherwise come
            # back vouched for.
            payload = dict(payload, nonce=nonce)
        else:
            payload = None
        self._check_gpus(payload, nonce, check, "this request's nonce")
        if payload is not None and payload.get("evidence_list"):
            # The quote's report data is the signing key and our nonce, or the gateway's
            # keyset and our nonce: nothing in it commits to the GPU evidence. Live (Nov 11
            # 2026, SealedLore), TEE/qwen3.6-35b-a3b's report carried 8 GPUs where
            # RedPill's own record of its host (NEAR AI) had none.
            check.fall_short(GPUS_LOOSE)
            check.note("the quote does not commit to the GPU evidence, so the GPUs may be "
                       "another machine's")
        self.signing_address, self.signers, self.instances = address, signers, False
        self._take_keyset(keyset if tie else None, tie, check)
        return check.attestation(self.model, bound, signing_address=address,
                                 signers=signers, attested=attested)

    def _take_keyset(self, keyset, tie, check):
        """The gateway's receipt-signing keys (RedPill's aci/1 workload_keyset), kept
        for the replies' receipts (check_reply) only when tied to the quote: it commits
        to them (RedPill's statement, or the gateway's own report), or they are
        published with the signing key it binds (nano-gpt's other report, Nov 2026),
        the weaker tie. A keyset tied neither way, or past its time, is not used, and
        receipts go unread. From SealedLore (Nov 2026)."""
        self.keyset = self.keyset_digest = None
        if keyset is None:
            return
        not_after = keyset.get("not_after")
        if not isinstance(not_after, int) or isinstance(not_after, bool) \
                or not_after <= time.time():
            check.note("its receipt keys have expired, so receipts are not checked")
            check.fall_short("receipt keys expired")
            return
        self.keyset, self.keyset_digest = keyset, _digest(_canonical(keyset))
        check.note(tie)

    def _attest_instances(self, body, nonce, gateway=None, unheard=""):
        """Per instance: each quote binds an instance key, which signed our nonce.

        For each instance, all of these before it counts:
          - its certificate's public key hashes to the second half of its quote's
            report data, so the key belongs to that TD (the certificate's own issuer,
            the provider's private CA, is not a trust anchor and is not relied on);
          - that key's signature over `attested_body` verifies, and the body carries
            our nonce and exactly this quote - so an instance whose key the hardware
            vouches for answered this request;
          - the quote passes Intel's checks, like any other;
          - the GPU evidence - the signed copy - passes NVIDIA's checks. It is made with
            the first half of the report data as its nonce (measured live: NVIDIA's
            verdict matches that and nothing else), so it is bound to the quote, and
            through the signature to this request.
        The instances are checked in parallel; the attestation takes the worst of them.

        A model Chutes answers first falls back to RedPill now and then (nano-gpt, Nov
        10 2026: TEE/glm-5.1, TEE/glm-5.2, TEE/kimi-k2.6). With the gateway attested
        too (`gateway`), such a reply - it names a receipt - is checked against the
        gateway's bound keys, and the gateway's checks count with the instances'. Its
        shortfall among them: a request may be answered by RedPill's gateway, which
        does not show the model's host, so Strict refuses such a model as it does any
        other the gateway answers. SealedLore counts it whole; this app does not. And
        where nano-gpt gave no report of the gateway for a reason but that RedPill does
        not serve the model (`unheard`), whether it may answer is not known: that falls
        short too (GATEWAY_UNCHECKED), so that an outage never reads better than the
        gateway's report would.
        """
        failed = [str(i) for i in body.get("failed_instance_ids") or []]
        instances = body["evidence"]
        if failed:
            raise PrivacyError(f"{len(failed)} of {len(failed) + len(instances)} of "
                               f"{self.model}'s instances could not be attested, and a "
                               f"request could be routed to one of them")
        if not instances:
            raise PrivacyError(f"{self.model}'s attestation listed no instances")
        try:
            _instance_key = _instance_verifier()
        except ImportError:
            raise PrivacyError(f"{self.model}'s instances can only be tied to our nonce by "
                               f"checking their signatures, which needs the cryptography "
                               f"package (python3-cryptography)")

        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=min(8, len(instances))) as pool:
            results = list(pool.map(
                lambda item: self._check_instance(item, nonce, _instance_key), instances))
        check = _Checks(f"each of {len(instances)} instances' keys, bound into its TDX "
                        f"quote, signed our nonce")
        for result in results:
            check.merge(result)
        summary = (f"{len(instances)} instance{'s' if len(instances) != 1 else ''}, each "
                   f"key bound to our nonce")
        self.signing_address, self.instances = None, True
        if gateway is None:
            if unheard:
                check.fall_short(GATEWAY_UNCHECKED)
                check.note(f"nano-gpt gave no report of RedPill's gateway, which answers "
                           f"some models Chutes serves first now and then, just now "
                           f"({unheard}): a reply it answered could not be checked")
            self.signers = frozenset()
            self._take_keyset(None, "", check)
            attestation = check.attestation(self.model, summary, instances=len(instances),
                                            attested="instances")
            attestation.detail += ("; this provider signs no replies, so answers show as "
                                   "unsigned")
            return attestation
        check.merge(gateway.check)
        check.note("RedPill's gateway answers it instead now and then, and passes the "
                   "request on to a host of its own: such a reply is checked against the "
                   "gateway's attested keys, and its host is the gateway's word, not "
                   "attested here")
        self.signers = gateway.signers
        self._take_keyset(gateway.keyset, "a reply RedPill's gateway answers instead is "
                                          "checked against its attested keys", check)
        attestation = check.attestation(self.model, summary + ", and RedPill's gateway's "
                                        "keys", signers=self.signers,
                                        instances=len(instances), attested="instances")
        attestation.detail += ("; the instances sign no replies, so their answers show as "
                               "unsigned")
        return attestation

    def _check_instance(self, item, nonce, verify_signature):
        name = unsealed_words(item.get("instance_id"), 8) or "an instance"
        try:
            raw = base64.b64decode(item["quote"])
            quote = dcap.parse_quote(raw)
            signed = base64.b64decode(item["attested_body"])
            certificate = base64.b64decode(item["certificate"])
            signature = base64.b64decode(item["signature"])
        except (KeyError, TypeError, ValueError, binascii.Error, dcap.DcapError) as e:
            raise PrivacyError(f"{self.model}'s instance {name} sent unreadable evidence "
                               f"({e})")
        key_hash = verify_signature(certificate, signed, signature)
        if key_hash is None:
            raise PrivacyError(f"{self.model}'s instance {name} did not sign its evidence "
                               f"with the key it presented")
        if quote.report_data[32:] != key_hash:
            raise PrivacyError(f"{self.model}'s instance {name} signed with a key its TDX "
                               f"quote does not bind")
        try:
            attested = safejson.loads(signed)
            evidence = attested["evidence"]
            if not isinstance(evidence, dict):
                raise TypeError(type(evidence).__name__)
        except (ValueError, KeyError, TypeError):
            raise PrivacyError(f"{self.model}'s instance {name} signed unreadable evidence")
        if attested.get("nonce") != nonce:
            raise PrivacyError(f"{self.model}'s instance {name} did not sign our nonce")
        # The quote as the instance signed it: "tdx_quote" until Nov 2026, "quote" since
        # (live). Every copy it signed must be this quote, and there must be one.
        signed_quotes = [evidence[field] for field in ("quote", "tdx_quote")
                         if evidence.get(field)]
        if not signed_quotes or not all(_decodes_to(copy, raw) for copy in signed_quotes):
            raise PrivacyError(f"{self.model}'s instance {name} signed a different quote")

        check = _Checks()
        self._check_quote(raw, check)
        gpu = _json(evidence.get("nvtrust_evidence"))
        payload = None
        if isinstance(gpu, list) and gpu:
            payload = {"nonce": quote.report_data[:32].hex(),
                       "arch": gpu[0].get("arch", "HOPPER"), "evidence_list": gpu}
        self._check_gpus(payload, quote.report_data[:32].hex(), check,
                         "the nonce its quote binds")
        check.quote = QuoteFacts.of(quote)
        return check

    def check_instance(self, item, nonce):
        """One instance's evidence checked as _attest_instances checks each (certificate
        key bound into the quote and signing our nonce and this quote, Intel's checks,
        NVIDIA's for the nonce the quote binds), for a client that chooses its instance
        and leaves out one that fails (chutes.py). Refuses (PrivacyError) as a failing
        instance refuses there; evidence in a shape that raises anything else is refused
        named by what it raised. What it found, with its quote's report data and
        registers in `quote`. Within an `attempt`, given what is left of its time."""
        try:
            verify_signature = _instance_verifier()
        except ImportError:
            raise PrivacyError(_unchecked_without_cryptography(self.model))
        try:
            return self._check_instance(item, nonce, verify_signature)
        except PrivacyError:
            raise
        except netguard.RequestError as e:
            raise PrivacyError(f"{self.model}'s instance evidence could not be checked: "
                               f"{unsealed_words(e, 300)}") from e
        except Exception as e:      # whatever reading the evidence raised: refused
            raise PrivacyError(f"{self.model}'s instance evidence could not be read: it "
                               f"is not in the shape it should be "
                               f"({type(e).__name__})") from e

    @contextmanager
    def attempt(self, deadline):
        """Checks made outside attest() (check_instance) held to `deadline`
        (time.monotonic), as attest() holds its own to ATTEMPT_SECONDS (_left)."""
        self._deadline = deadline
        try:
            yield
        finally:
            self._deadline = None

    def _check_quote(self, raw, check):
        """Intel's verification of one quote, into `check`. Refuses a bad quote, and
        one that cannot be checked at all."""
        self._left()
        try:
            intel = self._intel(raw, self.session)
        except ImportError:
            # Without its signatures checked, a quote is bytes anyone could have
            # written, and a reply "signed by the attested enclave" would be signed by
            # whatever key they named.
            raise PrivacyError(_unchecked_without_cryptography(self.model))
        except dcap.DcapError as e:
            # On one line, without what cannot be seen (unsealed_words): a refusal can
            # name a certificate of the quote's own chain, which anyone could have made.
            # As DA Toolkit's (Nov 2026).
            raise PrivacyError(f"{self.model}'s Intel TDX quote failed verification: "
                               f"{unsealed_words(e, 300)}")
        else:
            check.note(*intel.notes)
            check.tcb(intel.status)
            check.quotes += 1
            if not intel.collateral:
                check.fall_short("Intel TCB unchecked")
            elif intel.status != "UpToDate":
                check.fall_short(f"Intel TCB {intel.status}")

    def _check_gpus(self, payload, nonce, check, bound_to):
        """NVIDIA's verdict on one set of GPU evidence, into `check`."""
        if not (isinstance(payload, dict) and payload.get("evidence_list")):
            # Live, several TEE/ models send an empty evidence list: not a rejection,
            # but nothing for NVIDIA to vouch for either.
            check.fall_short("no GPU evidence")
            check.note("no GPU evidence was offered")
            check.summary_gpu.add("no GPU evidence")
            return
        answer = self._nras_answer(payload)
        if answer is None:
            check.fall_short("GPUs unverified")
            check.note("NVIDIA's attestation service could not be reached")
            check.summary_gpu.add("GPUs unverified")
            return
        try:
            gpus = self._nvidia(answer, nonce, self.session)
        except ImportError:
            raise PrivacyError(_unchecked_without_cryptography(self.model))
        except nras.KeysUnavailable as e:
            # NVIDIA's signatures go unchecked, but its answer came over TLS from its
            # own service, so what the answer says of itself is still held to: a
            # verdict that says no is believed, and one made for another nonce or
            # outside its time - evidence replayed from another request - is refused.
            claims = _jwt_claims(answer)
            if not any(c.get("x-nvidia-overall-att-result") is True for c in claims):
                raise PrivacyError(f"NVIDIA rejected {self.model}'s GPU evidence")
            try:
                for token in claims:
                    nras._claims_hold(token, nonce, time.time())
            except nras.NrasError as refused:
                raise PrivacyError(f"{self.model}'s GPU attestation failed: "
                                   f"{unsealed_words(refused, 300)}")
            check.summary_gpu.add("NVIDIA's verdict unchecked")
            check.fall_short("NVIDIA signature unchecked")
            check.note(f"{e}, so NVIDIA's verdict is unchecked")
        except nras.NrasError as e:
            raise PrivacyError(f"{self.model}'s GPU attestation failed: "
                               f"{unsealed_words(e, 300)}")
        else:
            check.gpus += gpus
            check.note(f"NVIDIA's signed verdict vouches for {gpus} GPU"
                       f"{'s' if gpus != 1 else ''}, for {bound_to}")

    def _nras_answer(self, payload):
        """NRAS's answer to the GPU evidence, or None if the service could not be
        reached. An answer of HTTP 4xx is NVIDIA refusing the evidence."""
        try:
            response = self.session.post(NRAS_URL, json=payload, timeout=self._left())
        except netguard.RequestError:
            return None
        if response.status_code >= 500:
            return None
        if response.status_code >= 400:
            raise PrivacyError(f"NVIDIA rejected {self.model}'s GPU evidence "
                               f"(HTTP {response.status_code})")
        try:
            return response.json()
        except ValueError:
            return None

    def check_reply(self, response_id, receipt_id=None, body_hash=None, route=None,
                    sent_at=None, altered=False, carried=None):
        """(state, sentence): check()'s, nothing more looked up."""
        found = self.check(response_id, receipt_id=receipt_id, body_hash=body_hash,
                           route=route, sent_at=sent_at, altered=altered, carried=carried)
        return found.state, found.detail

    def check(self, response_id, receipt_id=None, body_hash=None, route=None,
              name_upstream=False, sent_at=None, altered=False, carried=None):
        """Whether this reply was the attested enclave's, as it arrived: a ReplyCheck,
        VERIFIED, SIGNED, FAILED or UNCHECKED, with a sentence saying why.

        nano-gpt's record of a reply (Nov 2026: RedPill's signed receipts), looked up by
        the receipt id its headers named, else by the reply's own id:
          - `text`, "sha256(request):sha256(response)" as the gateway hashed them,
            signed (EIP-191) by the key the attestation bound;
          - the response's hash, that of the exact bytes the stream carried
            (`body_hash`, "sha256:...", hashed by ai.py as they were read) - but for a
            model whose stream nano-gpt rebuilds (REBUILT_STREAMS), whose bytes are not
            compared. Where they differ, the price nano-gpt takes out of a reply is looked
            for and put back in the bytes themselves (`carried`, a tee_price.Carried): one
            that makes them those signed proves that nothing else was changed, and the
            reply is verified, whatever nano-gpt says of it. Where none does, it fails.
            Where neither can be said - not every price could be tried and nano-gpt says it
            changed the reply (`altered`, says_altered), or it did not arrive whole (no
            `body_hash`) - it is UNCHECKED, and never SIGNED, or nano-gpt could have any
            change read so (SealedLore 3f3fcd0c, Dec 29 2026);
          - RedPill's receipt, signed (Ed25519) by a key of the keyset kept at
            attestation (_take_keyset), for the same two hashes, saying its upstream was
            verified, as nano-gpt requires (_receipt_holds);
          - and served for this request: after `sent_at` (time.time() as the request
            went) and before now, RECEIPT_CLOCK_SKEW_SECONDS either way (_served_for).
            The hashes alone tie a receipt to a stream, so an earlier exchange handed
            back whole, its bytes and receipt as they were, read "verified"; now one the
            gateway served at another time fails, and with no `sent_at` a receipt cannot
            be dated and the reply is unchecked. From SealedLore (1a61096, Nov 12 2026).

        "The key the attestation bound" is any of `signers`: the attested signing key,
        or the keys of the keyset the gateway's quote binds (Nov 10 2026), of which a
        model attested through the gateway alone has no other. A model attested by its
        instances (Chutes) signs no replies, and one that names no receipt is not looked
        up: only a reply RedPill's gateway answered instead names one, and is checked
        against the gateway's keys, where those were attested.

        VERIFIED: signed by the attested key, for these exact bytes, or these and the
        price that was taken out of them, its receipt holding where it was read. SIGNED:
        signed by it, the bytes of a kind that cannot be compared. FAILED: signed by
        another key, or for other bytes, or a receipt that does not hold or was served at
        another time than this request. UNCHECKED: no record could be read, its bytes
        could not be told from others, the gateway's keys changed since it was attested, or -
        for a model attested through the gateway alone (receipt_required) - no receipt
        held under the attested keys, the only word that the model's own enclave
        answered it.
        Until Nov 2026 only the signer was checked, so "signed" said nothing of the text
        shown. From SealedLore (Nov 2026).

        `name_upstream` (Settings > Privacy, "Name the provider behind each TEE reply"):
        for a reply that checks out with its receipt read under the attested keys, who
        ran its model too (`upstream`; served_by: a lookup on api.redpill.ai). It never
        changes the state. From SealedLore (44e145d)."""
        lookup = receipt_id or response_id
        if not lookup:
            return ReplyCheck(UNCHECKED, "the reply carried no id to check")
        if not self.signers or (self.instances and receipt_id is None):
            # The per-instance providers (Chutes) sign no replies: nano-gpt answers
            # "TEE signature is not available for this model". Their instances were each
            # attested instead. Only a reply RedPill's gateway answered names a receipt
            # (nano-gpt, Nov 10 2026).
            return ReplyCheck(UNCHECKED, ("this model's provider signs no replies; every "
                                          "instance that could answer was attested "
                                          "before sending"))
        try:
            body = self._signature(lookup, route, wait=receipt_id is not None)
        except PrivacyError as e:
            if getattr(e, "redirected", False):
                return ReplyCheck(UNCHECKED, str(e))
            # Live: some TEE/ models' providers keep no record of a reply.
            return ReplyCheck(UNCHECKED, "the provider kept no signature for this reply")
        text, signature = body.get("text"), body.get("signature")
        if not isinstance(text, str) or not isinstance(signature, str):
            return ReplyCheck(UNCHECKED, "the signature record held no text or signature")
        try:
            signer = recover_personal(text, signature)
        except ValueError:
            return ReplyCheck(FAILED, "the signature is not a valid signature")
        if signer.lower() not in self.signers:
            return ReplyCheck(FAILED, f"signed by {signer}, not {self._attested_keys()}")
        # Named as the attestation named it, where it named this one.
        key = (self.signing_address
               if (self.signing_address or "").lower() == signer.lower() else signer)
        request_hash, _colon, response_hash = text.partition(":")
        # However the model is written, as is_tee reads it.
        rebuilt = str(self.model).strip().lower() in {m.lower() for m in REBUILT_STREAMS}
        # What kept its text from being compared, though it could have been.
        price, untold = None, "" if body_hash or rebuilt else (
            "it did not arrive whole, so its text could not be compared with the record "
            "the attested key signed")
        if body_hash and not rebuilt and f"sha256:{response_hash.lower()}" != body_hash:
            price = tee_price.restored(carried, response_hash)
            if price == tee_price.MORE and altered:
                return ReplyCheck(FAILED, (f"the attested key {key} signed a record of "
                                           f"other bytes than the reply that came: "
                                           f"nano-gpt says it changed it, and more than "
                                           f"the price it takes out was changed"))
            if price == tee_price.MORE or (price == tee_price.UNTOLD and not altered):
                return ReplyCheck(FAILED, (f"the attested key {key} signed a record of "
                                           f"other bytes than the reply that came"))
            if price == tee_price.UNTOLD:
                untold = ("nano-gpt says it changed it after it was signed, and whether it "
                          "changed more than the price it takes out could not be told")
        receipt = body.get("receipt")
        read = isinstance(receipt, dict) and self.keyset is not None
        if read:
            try:
                holds = self._receipt_holds(receipt, request_hash, response_hash)
            except PrivacyError as e:
                return ReplyCheck(UNCHECKED, str(e))
            if not holds:
                return ReplyCheck(FAILED, "RedPill's receipt for it does not hold")
            try:
                elsewhen = self._served_for(receipt, sent_at)
            except PrivacyError as e:
                return ReplyCheck(UNCHECKED, str(e))
            if elsewhen:
                return ReplyCheck(FAILED, elsewhen)
        if self.receipt_required and not read:
            # Attested through the gateway alone, the gateway's signature says only that
            # the reply passed through it: its receipt is its word that the model's own
            # enclave answered, and without one that holds under the attested keys, that
            # much was not checked. A model attested itself needs none: its own key
            # signed the record. From SealedLore (Nov 11 2026).
            why = ("its receipt could not be read under the attested keys"
                   if isinstance(receipt, dict) else "it came with no receipt")
            return ReplyCheck(UNCHECKED, (f"{why}, and through RedPill's gateway alone only "
                                          f"a receipt says the model's own enclave answered "
                                          f"it: the gateway's signature on its record says "
                                          f"only that it passed through"))
        if untold:
            # Never SIGNED: nano-gpt could have any change read so, by owning up to one and
            # making the prices take too long, or by ending the reply early. From
            # SealedLore (3f3fcd0c, Dec 29 2026).
            return ReplyCheck(UNCHECKED, untold)
        held = "; RedPill's receipt for it holds" if read else ""
        if not rebuilt:
            put_back = (f" once what RedPill charged for it (${price}), which nano-gpt "
                        f"takes out, is put back" if price else "")
            found = ReplyCheck(VERIFIED, (f"signed by the attested key {key}, for the exact "
                                          f"bytes that came{put_back}{held}"))
        else:
            found = ReplyCheck(SIGNED, (f"signed by the attested key {key}{held}; its text "
                                        f"was not compared with the record: nano-gpt "
                                        f"rebuilds this model's stream"))
        if not name_upstream:
            return found
        if not read:
            # A session named by a receipt that was not read under the attested keys is
            # anyone's word.
            return ReplyCheck(found.state, found.detail, TeeUpstream(
                note="its receipt was not read under the attested keys"))
        try:
            upstream = self.served_by(receipt)
        except Exception as e:  # noqa: BLE001 - the lookup never fails the reply's check
            upstream = TeeUpstream(note=f"its provider could not be looked up "
                                        f"({type(e).__name__})")
        return ReplyCheck(found.state, found.detail, upstream)

    def served_by(self, receipt):
        """Who ran the model of a reply whose receipt held (check), by RedPill's public
        record of its gateway's session with that machine: named by the receipt, read
        once a session (_session_record). Not for a model Chutes serves: each of its
        instances has a session of its own, megabytes each, and its replies spread over
        them. What the record says is RedPill's word; whatever kept it from being read
        is a note, never a failure. From SealedLore (44e145d, Nov 11 2026)."""
        event = next((e for e in receipt.get("event_log") or []
                      if isinstance(e, dict) and e.get("type") == "upstream.verified"), {})
        model = unsealed_words(event.get("model_id") or "", 80)
        if self.instances:
            return TeeUpstream(model=model, note=(
                "not looked up for a model Chutes serves: each of its instances has a "
                "record of its own, megabytes each"))
        session_id = event.get("session_id")
        if not (isinstance(session_id, str) and re.fullmatch(r"[0-9a-f]{64}", session_id)):
            return TeeUpstream(model=model, note="its receipt names no session")
        try:
            record = _session_record(self.session, session_id)
        except PrivacyError as e:
            return TeeUpstream(model=model, note=str(e))
        served = _int(receipt.get("served_at"))
        if served is None or not record.established <= served <= record.expires:
            return TeeUpstream(model=model,
                               note="it was served outside the session its receipt names")
        return TeeUpstream(name=record.name or "an unnamed provider",
                           verifier=record.verifier, scope=record.scope, gpus=record.gpus,
                           model=model)

    def _attested_keys(self):
        """The keys a reply's record may be signed by, as a sentence names them."""
        if self.signing_address and self.signers == {self.signing_address.lower()}:
            return f"the attested {self.signing_address}"
        return "any key the attestation bound (" + ", ".join(sorted(self.signers)) + ")"

    def _signature(self, lookup, route, wait):
        """The reply's record, or PrivacyError. For a reply that named its receipt, asked
        again while it is not ready (404, 502, 503), for RECEIPT_WAIT_SECONDS: a stream's
        receipt is complete just after it ends. One that named none is asked once:
        live, replies that named none had no record to wait for."""
        path = f"/tee/signature/{quote(lookup, safe='')}"
        deadline = time.monotonic() + (RECEIPT_WAIT_SECONDS if wait else 0)
        while True:
            try:
                return self._get(path, {"model": self.model}, route=route)
            except PrivacyError as e:
                ready_later = getattr(e, "status_code", None) in (404, 502, 503)
                if not ready_later or time.monotonic() >= deadline:
                    raise
            time.sleep(RECEIPT_RETRY_SECONDS)

    def _receipt_holds(self, receipt, request_hash, response_hash):
        """Whether the receipt was signed by a key of the attested keyset, under that
        keyset, for this exchange - the hashes the attested key signed - and says its
        upstream was verified, as nano-gpt requires. PrivacyError when the gateway's
        keys have changed since: not a reply that failed, one that cannot be judged."""
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        if receipt.get("workload_keyset_digest") != self.keyset_digest:
            # The gateway renews its keys now and then.
            raise PrivacyError("the gateway's keys changed since it was attested")
        served = receipt.get("served_at")
        if receipt.get("api_version") != "aci/1" or not isinstance(served, int):
            return False
        if served >= self.keyset.get("not_after", 0):
            return False
        named = receipt.get("key_id")
        entry = next((key for key in self.keyset.get("receipt_signing_keys") or []
                      if isinstance(key, dict) and key.get("key_id") == named), None)
        if entry is None or entry.get("algo") != "ed25519":
            return False
        unsigned = {key: value for key, value in receipt.items() if key != "signature"}
        try:
            Ed25519PublicKey.from_public_bytes(_hex(entry.get("public_key"))).verify(
                _hex(receipt.get("signature")), _canonical(unsigned))
        except (InvalidSignature, ValueError, TypeError):
            return False
        events = {}
        for event in receipt.get("event_log") or []:
            if isinstance(event, dict):
                events.setdefault(str(event.get("type")), event)
        hashes = (events.get("request.received", {}).get("body_hash"),
                  events.get("response.returned", {}).get("body_hash"))
        if hashes != (f"sha256:{request_hash.lower()}", f"sha256:{response_hash.lower()}"):
            return False
        upstream = events.get("upstream.verified", {})
        return upstream.get("result") == "verified" and upstream.get("required") is True

    def _served_for(self, receipt, sent_at):
        """Why a receipt that holds (_receipt_holds) is not this request's, or None when
        it is: the attested gateway signed that it served the exchange after the request
        was sent (`sent_at`, time.time()) and before now, RECEIPT_CLOCK_SKEW_SECONDS
        either way. Its hashes and signature are an earlier exchange's as much as this
        one's: a relay could hand back an old signed stream with its receipt. PrivacyError
        when the request's time is not known, so that the receipt cannot be dated."""
        if sent_at is None:
            raise PrivacyError("when its request was sent is not known, so its receipt "
                               "could not be held to it")
        served = receipt.get("served_at")
        if sent_at - RECEIPT_CLOCK_SKEW_SECONDS <= served \
                <= self._wall() + RECEIPT_CLOCK_SKEW_SECONDS:
            return None
        return ("RedPill's receipt for it says the gateway served it at another time than "
                "this request was sent: an earlier exchange handed back, its record and "
                "receipt with it")


# ---- one operation ------------------------------------------------------------------

def _signs(attestation, receipt_id):
    """Whether a TEE reply is one the keys its model's attestation bound were to sign:
    it bound some (its signing key, or the gateway's keys), and - for a model attested
    by its instances, which sign none - the reply named a receipt, so RedPill's gateway
    answered it instead (Nov 10 2026)."""
    if attestation is None:
        return False
    signers = getattr(attestation, "signers", ()) or (
        (attestation.signing_address,) if attestation.signing_address else ())
    return bool(signers) and (receipt_id is not None
                              or not getattr(attestation, "instances", 0))


def _alongside(work, name):
    """`work` begun on a thread of its own; the function returned gives what it returned,
    or raises what it raised - or late(), once it has been waited for `seconds`: the
    thread, a daemon, is then left to finish, and nothing it brings is used."""
    done, result, failure = threading.Event(), [], []

    def run():
        try:
            result.append(work())
        except BaseException as e:      # handed back to the caller
            failure.append(e)
        finally:
            done.set()

    def answer(seconds, late):
        if not done.wait(seconds):
            raise late()
        if failure:
            raise failure[0]
        return result[0]

    threading.Thread(target=run, daemon=True, name=name).start()
    return answer


class _Attesting:
    """The model's attestation while it is being made, for the threads that
    ask meanwhile: they wait for its answer rather than attest it again."""

    def __init__(self):
        self.done = threading.Event()
        self.attestation = None
        self.error = None


class PrivacySession:
    """One operation's Privacy Mode: its model, and what its enclave proved.

    Made once, when an operation starts - a Detect Chapters dialog opened, an
    Identify Library run, a test in Settings - from the settings at that
    moment (ai.settings_from), and kept by that operation to its end. Nothing
    reads the Privacy Mode settings again for it, which is what makes "an
    operation cannot leave Privacy Mode part way" true by construction.

    Thread-safe, and its lock is never held across the network: a worker
    thread does the attesting, which can take a minute, while the GUI thread
    reads `attestation` for what it shows. `clock` ages attestations: the boot
    clock, which runs on while the machine sleeps, unless a test gives another.

    `strict`: refuse an attestation that proved less than it could
    (Attestation.fell_short), and attest a TEE model again after a reply that
    proved less than a verified one, as every operation does after one whose
    check failed (check_reply). Fixed for the operation, like its model.
    """

    def __init__(self, api_url, api_key, model, request_timeout=240,
                 tee_factory=TeeClient, sealed_factory=None, clock=dcap.since_boot,
                 strict=False, kind=None, service=""):
        self.api_url = api_url
        self.api_key = api_key
        self.model = str(model or "").strip()
        # By the model's id, unless the address says more (ai._session, levels.py): every
        # model on Tinfoil's API and Chutes' -TEE models are end-to-end encrypted too, each
        # through its own sealed client (`sealed_factory`), whose service is `service`.
        self.kind = kind if kind is not None else kind_of(self.model)
        self.service = service
        self.request_timeout = request_timeout
        self.strict = bool(strict)
        self._tee_factory = tee_factory
        self._sealed_factory = sealed_factory
        self._clock = clock
        self._lock = threading.RLock()
        self._tee = None
        self._sealed = None
        self._attesting = None          # _Attesting, while the model is attested
        self.attestation = None         # the newest check that held
        self._attested_at = None        # the clock when that check began
        self._doubted = False           # a TEE model to attest again: see check_reply
        self._refused = False           # refused since it last attested well
        self._listed = False            # the relay's list was read for it
        self._receipts = []
        # Called with (event, detail) from whichever thread is working:
        # "attesting", "attested" (detail: Attestation), "refused" (detail:
        # message), "receipt" (detail: Receipt).
        self.listener = None

    # ---- events ---------------------------------------------------------------------

    def _emit(self, event, detail=None):
        listener = self.listener
        if listener is not None:
            listener(event, detail)

    # ---- attestation ----------------------------------------------------------------

    def sealed_client(self):
        """The end-to-end encrypted client the private/ model is sent through.
        One per operation, so its requests share one attestation of the
        enclave, renewed as sealed.py says, and its cache secret - ours, random,
        never stored - lasts exactly as long as the operation."""
        with self._lock:
            if self._sealed is None:
                factory = self._sealed_factory
                if factory is None:
                    from . import sealed
                    factory = sealed.PrivateModeClient
                self._sealed = factory(self.api_url, self.api_key, self.request_timeout)
                self._sealed.reattested = self._reattested
            return self._sealed

    def ensure(self):
        """Attest the model's enclave if it has not been, or not lately, and
        return what it proved.

        A TEE enclave is attested before its first use, and again once its
        attestation is TEE_MAX_AGE_SECONDS old on the session's clock; every
        reply's signature is checked against the key its newest attestation
        named. The end-to-end encrypted enclave is attested again by sealed.py
        whenever its proof is five minutes old, before anything is sealed.
        Raises PrivacyError, having sent nothing, when the enclave cannot be
        trusted - or, with strict attestation, when it proved less than it
        could.

        No lock is held while the enclave is asked. A thread that asks while
        another is attesting waits for that one's answer and is given it: the
        model is never attested twice at once."""
        if self.kind is None:
            raise PrivacyError(f"{self.model or 'No model'} runs in no attested enclave; "
                               f"nothing was sent")
        with self._lock:
            known = self.attestation
            if self.kind == TEE and known is not None and not self._due():
                return known
            attesting = self._attesting
            waiting = attesting is not None
            if not waiting:
                attesting = self._attesting = _Attesting()
        if waiting:
            # Another thread is attesting this model: its answer is this one's too -
            # waited for as long as an attestation may take, and a little more, not for
            # good.
            if not attesting.done.wait(WAIT_BEHIND_SECONDS):
                raise PrivacyError(f"{self.model}'s attestation for another request did "
                                   f"not end within {ATTEMPT_SECONDS / 60:g} minutes; "
                                   f"nothing was sent")
            if attesting.error is not None:
                raise attesting.error
            if attesting.attestation is None:
                raise PrivacyError(f"{self.model}'s attestation was interrupted; nothing "
                                   f"was sent")
            return attesting.attestation
        try:
            attesting.attestation = self._attest(known)
        except PrivacyError as e:
            attesting.error = e
            raise
        finally:
            with self._lock:
                self._attesting = None
            attesting.done.set()
        return attesting.attestation

    def _due(self):
        """Whether a TEE model must be attested again before anything more is
        sent to it: its attestation is too old, or a reply of it was doubted
        (check_reply)."""
        if self._doubted or self._attested_at is None:
            return True
        age = self._clock() - self._attested_at
        return not 0 <= age < TEE_MAX_AGE_SECONDS

    def _attest(self, known):
        """Attest the enclave now, telling the listener. `known` is the
        attestation it last gave, if any."""
        model = self.model
        announce = known is None or self.kind == TEE
        if announce:
            self._emit("attesting")
        started = self._clock()
        try:
            if self.kind == E2EE:
                client = self.sealed_client()
                if not self._listed:
                    # The enclave is Tinfoil's router whatever the model, so a
                    # model nano-gpt has retired would attest: its list first.
                    client.check_offered(model)
                    self._listed = True
                attestation = client.attest(model)
            else:
                with self._lock:
                    if self._tee is None:
                        self._tee = self._tee_factory(self.api_url, self.api_key, model)
                    client = self._tee
                attestation = client.attest()
            lacking = attestation.fell_short if self.strict else []
            if lacking:
                raise PrivacyError(
                    f"{model}'s enclave proved less than it could "
                    f"({', '.join(lacking)}), and strict attestation is on"
                    + ("; nano-gpt's TEE/ models come through RedPill's gateway, which "
                       "cannot prove more: choose a private/ model, sealed end to end, "
                       "in Settings → AI" if GATEWAY_SHORTFALL in lacking else
                       "; Chutes' end-to-end encryption is always partial privacy: switch "
                       "Strict off to use it, or choose Tinfoil or a Nano-GPT private/ model"
                       if WORKLOAD_UNMEASURED in lacking else ""))
        except ModelRetired as e:
            self._refuse(str(e))
            raise
        except PrivacyError as e:
            self._refuse(str(e))
            raise PrivacyError(f"{e}; nothing was sent") from e
        except Exception as e:  # the SDK's own errors, network failures
            message = f"{model}'s enclave could not be attested: {unsealed_words(e, 500)}"
            self._refuse(message)
            raise PrivacyError(f"{message}; nothing was sent") from e
        self._accept(attestation, started, announce or known.detail != attestation.detail)
        return attestation

    def _refuse(self, message):
        with self._lock:
            self._refused = True
        self._emit("refused", message)

    def _accept(self, attestation, started, changed):
        """Keep `attestation`, and tell the listener when it says something new.
        One the sealed client made goes back to it: only now, Strict and all,
        may anything be sealed to its proof (PrivateModeClient.accept)."""
        # When the enclave proved it, which may have been a few requests ago.
        made = getattr(attestation.proof, "checked_at", None)
        if made:
            attestation.checked_at = made
        with self._lock:
            self.attestation = attestation
            self._attested_at = started
            self._doubted = False
            recovered = self._refused
            self._refused = False
        if self.kind == E2EE and self._sealed is not None:
            self._sealed.accept(attestation)
        if changed or recovered:
            self._emit("attested", attestation)

    def _reattested(self, model, attestation):
        """sealed.py is about to seal to a proof this session has not accepted:
        one it attested in the middle of a request, its key rotated or its
        proof aged since ensure(). It is held to what every attestation of the
        session is held to. Raises PrivacyError to refuse it."""
        lacking = attestation.fell_short if self.strict else []
        if lacking:
            message = (f"{model}'s enclave, attested again, proved less than it could "
                       f"({', '.join(lacking)}), and strict attestation is on")
            self._refuse(message)
            raise PrivacyError(f"{message}; nothing was sent")
        known = self.attestation
        self._accept(attestation, self._clock(),
                     known is None or known.detail != attestation.detail)

    def check_reply(self, response_id, receipt_id=None, body_hash=None, route=None,
                    sent_at=None, name_upstream=False, altered=False, carried=None):
        """Record and return what can be said about one reply. `receipt_id`,
        `body_hash` and `route` are what a TEE reply's stream said of itself: the
        receipt id and route nano-gpt's headers named, and the hash of every byte
        it carried (TeeClient.check_reply), `carried`, those bytes, and `altered`,
        whether the headers say nano-gpt changed them (says_altered); `sent_at`,
        when its request went (time.time()), which its receipt must have been
        served after.
        `name_upstream` (Settings → Privacy, on when the run began and still on
        at this reply: ai._names_upstreams):
        and who ran a TEE reply's model, by RedPill's record of its session
        (TeeClient.check), on the receipt; it changes nothing else.

        A TEE reply whose check failed - signed by another key, for other bytes,
        or with a receipt that does not hold or was served at another time - has
        its model attested again before anything more is sent to it, whatever the
        mode: until Nov 2026 only strict attestation did so, where every other DA
        app does in every mode. With strict attestation, so does one that proved
        less than a verified one where the attested keys were to sign it (_signs):
        a record that could not be read, or a text that could not be compared with it."""
        if self.kind == E2EE:
            # The suite it was sealed with, said beside it (DA Assistant's 1cedde2).
            sealing = getattr(self.attestation, "sealing", "") or ""
            receipt = Receipt(self.model, E2EE, SEALED, {
                "chutes": "decrypted here, each piece in its counted place; only the "
                          "attested Chutes instance could have sealed it",
                "tinfoil": "decrypted here; only Tinfoil's attested router could have "
                           "sealed it"}.get(getattr(self, "service", ""),
                                            "decrypted here; only the attested enclave "
                                            "could have sealed it")
                + (f"; sealed with {SUITE_WORDS.get(sealing, sealing)}" if sealing else ""),
                sealing=sealing)
        elif self._tee is None:
            receipt = Receipt(self.model, TEE, UNCHECKED,
                              "the enclave had not been attested")
        else:
            upstream = None
            if name_upstream and callable(getattr(self._tee, "check", None)):
                found = self._tee.check(response_id, receipt_id=receipt_id,
                                        body_hash=body_hash, route=route,
                                        sent_at=sent_at, name_upstream=True,
                                        altered=altered, carried=carried)
                state, detail, upstream = found.state, found.detail, found.upstream
            else:
                state, detail = self._tee.check_reply(response_id, receipt_id=receipt_id,
                                                      body_hash=body_hash, route=route,
                                                      sent_at=sent_at, altered=altered,
                                                      carried=carried)
            receipt = Receipt(self.model, TEE, state, detail, upstream=upstream)
        with self._lock:
            self._receipts.append(receipt)
            # Those of requests stopped before anyone read them are not kept for good.
            del self._receipts[:-RECEIPTS_KEPT]
            signs = _signs(self.attestation, receipt_id)
            if receipt.state == FAILED or (self.strict and signs
                                           and receipt.state in (UNCHECKED, SIGNED)):
                self._doubted = True
                receipt.doubted = True
        self._emit("receipt", receipt)
        return receipt

    def last_receipt(self):
        """The newest reply's receipt, or None."""
        with self._lock:
            return self._receipts[-1] if self._receipts else None

    # ---- what to show ---------------------------------------------------------------

    def caveats(self, name_upstreams=False):
        """What was not checked, or stays visible, for this kind of model. And,
        with `name_upstreams` (Settings → Privacy), whom naming a TEE/ reply's
        provider tells: RedPill, directly."""
        if self.kind == E2EE:
            return ("Before anything is sealed to it, the enclave's hardware report and "
                    "its software release, against Tinfoil's Sigstore record, are "
                    "checked, and every reply must come back sealed by it. nano-gpt "
                    "relays only ciphertext, but still sees your account, the model, "
                    "when you send, how much, and the cost.")
        if self.kind == TEE:
            return ("nano-gpt's gateway sees what is sent in the clear: the frames, the "
                    "names, the tracklist. A reply of a model whose provider signs them "
                    "is checked against the record the attested key signed, for the "
                    "exact bytes that came - with the price RedPill charged, which "
                    "nano-gpt takes out, put back - unless nano-gpt rebuilt its stream; "
                    "Chutes signs none, so its replies read not verified. Not "
                    "checked by this app: what was sent - the record hashes the request "
                    "as nano-gpt passed it on, so that it was this app's rests on "
                    "nano-gpt; where nano-gpt has no report of RedPill's gateway's own "
                    "for a model, that the gateway's receipt keys are in the quote; where "
                    "the gateway answers, that the model's own host is an enclave - each "
                    "reply's receipt says so, in the gateway's word; that the GPUs NVIDIA "
                    "vouched for are the attested machine's - its quote does not commit "
                    "to their evidence; and which software the enclave runs - its quote "
                    "shows genuine, current hardware holding a live key bound to this "
                    "app's nonce, and no measurement in it is compared with a published "
                    "one."
                    + (" Naming the provider behind each TEE reply is on (Settings → "
                       "Privacy): after a reply whose receipt holds, RedPill's record of "
                       "its session is read from api.redpill.ai, directly, not through "
                       "nano-gpt, so RedPill sees this computer's internet address (or the "
                       "proxy's) and that one of its models was used around then. Only the "
                       "session's id is sent, never what was sent to the model, nor the "
                       "key. What it names is RedPill's word." if name_upstreams else ""))
        return ""

    def details(self):
        """The model and what its enclave proved, for the details window."""
        attestation = self.attestation
        lines = [self.model]
        if attestation is None:
            lines.append("    not used yet: it will be attested before anything is sent "
                         "to it")
        else:
            when = time.strftime("%H:%M:%S", time.localtime(attestation.checked_at))
            lines.append(f"    {attestation.headline}, checked at {when}")
            # What was attested first, and what it leaves to someone's word; the
            # model's description below says the text passes in the clear.
            what = what_was_attested(attestation, clear=False)
            if what:
                lines.append(f"    {what}")
            if attestation.fell_short:
                lines.append(f"    less than it could prove: "
                             f"{', '.join(attestation.fell_short)}")
            lines.append(f"    {attestation.detail}")
            keys = list(attestation.signers) or (
                [attestation.signing_address] if attestation.signing_address else [])
            if keys:
                lines.append(f"    signing key{'s' if len(keys) != 1 else ''} "
                             f"{', '.join(keys)}")
        receipt = self.last_receipt()
        if receipt is not None:
            lines.append(f"    last reply: {receipt_label(receipt)[0]} - {receipt.detail}")
        lines.append(f"    {describe(self.model)[1]}")
        caveats = self.caveats()
        if caveats:
            lines.append(f"    {caveats}")
        return "\n".join(lines)


# ---- labels ---------------------------------------------------------------------------

OK, WARN, BAD = "ok", "warning", "error"


def attestation_label(attestation):
    """(text, tone) for what an enclave proved: its headline, which names what it was
    of and its shortfalls ("TEE gateway attested (RedPill's gateway, not the model's
    host, GPUs not tied to the quote)"), in amber where it fell short, and after it only
    what fell short that the headline does not say - an end-to-end encrypted enclave's
    older release, say. Each was said twice over."""
    if attestation is None:
        return "not attested yet", WARN
    lacking = attestation.fell_short
    if not lacking:
        return attestation.headline, OK
    unsaid = [what for what in lacking if what not in attestation.shortfalls]
    if not unsaid:
        return attestation.headline, WARN
    return f"{attestation.headline} - less than it could prove: {', '.join(unsaid)}", WARN


# What a TEE/ request's text passed on the way, for every mark that does not say it nearby.
_CLEAR = (" The text passed nano-gpt's servers in the clear; a private/ model is "
          "end-to-end encrypted instead.")
RECEIVED = "received by the attested TEE"
UNPROVEN = "⚠ not shown to reach the attested enclave"


def sent_label(receipt):
    """(text, tone, tip) for what was sent to a TEE/ model, from its reply's check
    (`receipt`, None when no reply was checked): received by the attested TEE only as
    far as that shows it - VERIFIED or SIGNED, a record the attested key signed naming
    the exchange. Otherwise not shown to reach the attested enclave: nano-gpt routes
    each request, Chutes signs no replies, and a model may be served elsewhere when its
    provider is busy. What Was Sent said "Sent it to the model's attested enclave"
    whatever its reply showed. Never "signed": that is the reply's. Here each request
    is one entry of What Was Sent, with one reply, and nothing of it is kept to be read
    again. From SealedLore (9af15c1), as DA Assistant's sent_badge has it (4f8bbce)."""
    if receipt is not None and receipt.state in (VERIFIED, SIGNED):
        return (RECEIVED, OK,
                "Received by the attested TEE: sent while its model's attestation held, and "
                "the record of its reply, signed by the attested key, names the exchange. "
                "For a model RedPill serves, that TEE is RedPill's gateway, which passed it "
                "on to the machine that runs the model." + _CLEAR)
    return (UNPROVEN, WARN,
            "Sent to the TEE model while its attestation held, but no signed record of "
            "its reply shows the attested enclave received it: nano-gpt routes each "
            "request, and this model's provider signs no replies (Chutes) or the check "
            "could not be made. A model may be served elsewhere when its provider is "
            "busy." + _CLEAR)


# What a TEE/ reply's verified or signed record leaves to RedPill's gateway's word.
_GATEWAYS_WORD = (" For a model RedPill serves, the attested key is RedPill's gateway's, "
                  "which passed the request on to the machine that runs the model: that "
                  "machine is the gateway's word, in its signed receipt, not checked by "
                  "this app (Check Attestation and What Was Sent say what was attested).")


def relay_of(session):
    """Who relayed a session's sealed requests, as a reply's tip names it: Tinfoil or
    Chutes for theirs (their own API), nano-gpt for its Private Mode."""
    return {"tinfoil": "Tinfoil", "chutes": "Chutes"}.get(
        getattr(session, "service", ""), "nano-gpt")


def receipt_tip(receipt, relay="nano-gpt"):
    """What one reply's mark means, for where it is shown: what the check showed, what
    it leaves to the gateway's word, and that a TEE/ reply's text passed nano-gpt in the
    clear, as SealedLore's marks say it (TEE_MARK_TIPS, 9af15c1); and, where the reply
    was doubted (Receipt.doubted), that its model is attested again. "" for none.
    From DA Assistant's receipt_badge (1a99042), in this app's words."""
    if receipt is None:
        return ""
    again = (" Its model is attested again before anything more is sent to it."
             if getattr(receipt, "doubted", False) else "")
    if receipt.state == SEALED:
        return f"End-to-end encrypted: {receipt.detail}. {relay} relayed ciphertext."
    # Who ran the model, where Settings asked and the lookup was made (upstream_words).
    upstream = getattr(receipt, "upstream", None)
    named = " " + upstream_words(upstream) if upstream is not None else ""
    if receipt.state == VERIFIED:
        return (f"TEE verified: {receipt.detail}." + _GATEWAYS_WORD + " What was sent is "
                "not covered: the record hashes the request as nano-gpt passed it on."
                + _CLEAR + named)
    if receipt.state == SIGNED:
        return (f"TEE signed, text not compared: {receipt.detail}. A change on its way "
                "here would not show." + _GATEWAYS_WORD + again + _CLEAR + named)
    if receipt.state == FAILED:
        return (f"Check failed: {receipt.detail}. This reply does not match its record: "
                "not signed by the attested key, not the text that was signed, or its "
                "receipt does not hold (another key, another reply, one served before this "
                "request was sent, or a model that was not verified)." + again)
    return (f"Not verified: {receipt.detail}. Nothing this app could check shows that the "
            "attested enclave wrote this text: nano-gpt routes each request, and a model "
            "may be served elsewhere when its provider is busy." + again + _CLEAR)


def receipt_label(receipt):
    """(text, tone) for one reply, from its receipt: what its check found, as DA
    Assistant's receipt_badge says it (Nov 2026). "Verified" only for a reply whose
    exact bytes the attested key's record names; one signed but not compared, or
    with no record to read, is amber, and one whose check failed is red."""
    if receipt is None:
        return "", OK
    if receipt.state == SEALED:
        return "✓ end-to-end encrypted" + suite_suffix(receipt.sealing), OK
    # Who ran the model, where Settings asked and the lookup named one: beside a mark its
    # receipt held under, the only marks a name rests on (SealedLore 44e145d).
    upstream = getattr(receipt, "upstream", None)
    run_by = (f" · run by {upstream_label(upstream)}"
              if upstream is not None and upstream.name else "")
    if receipt.state == VERIFIED:
        return "✓ TEE, verified" + run_by, OK
    if receipt.state == SIGNED:
        return "TEE, signed, text not compared" + run_by, WARN
    if receipt.state == FAILED:
        return "⚠ TEE, check failed", BAD
    return "⚠ TEE, not verified", WARN
