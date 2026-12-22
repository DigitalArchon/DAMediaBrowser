# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tinfoil's own API, end-to-end encrypted, with no relay in between. Preliminary.

SealedLore's providers/tinfoil_direct.py (built against captures of Tinfoil's public
listing and attestation, then run with its author's account: Nov 15 2026, and Tinfoil's
V3 attestation with post-quantum sealing on Dec 21 2026), in this app's shape: the
sealed client of sealed.py, which reaches the same router through nano-gpt's relay,
pointed at https://inference.tinfoil.sh/v1 instead. Shared with DA Assistant line for
line (this copy differs only in this docstring, its imports, the names of what is this
app's own: FOLDER_VARIABLE, INSTALL_COMMAND, and the hooks tests/test_shared_code.py
lists). Its sealing needs Privacy Mode's own environment (vendored.py: inside the
AppImage, or tools/install-private-mode.sh from source); the listing does not.

What differs from the relay (SealedLore's design, e2ee-providers.md section 1):

- **Attestation is Tinfoil's V3 format** (`v3_verify`), which its routers alone accept
  from Jan 16 2027. The document is fetched from the endpoint's own host
  (`/.well-known/tinfoil-attestation`, bound to a fresh 32-byte nonce) with the app's own
  client (netguard's Session: https only, no redirect followed, gzip or deflate at most,
  4 MB and a minute at most) and no key, and verified on this computer by tinfoil 0.16.1
  in a process of its own (tinfoil_v3.py), pinned to the router's repository. The
  document carries its own collateral (AMD's or Intel's certificates, the release's
  Sigstore record): nothing else is fetched, from GitHub, AMD, Intel or Tinfoil's ATC,
  and the old "latest release" lookup is gone from this path (the relay keeps its own).
  tinfoil 0.16.1 sits in a folder of its own (`verifier_folder`: the AppImage's, or a
  source install's beside Privacy Mode's packages, made by tools/install-private-mode.sh);
  without it nothing is sent, and nothing falls back to the older attestation. Its
  process runs on Privacy Mode's own packages (sealed.client_folders), ahead of the
  system's. The whole attempt has ATTEMPT_SECONDS.
- **Only the endpoint's own host.** The document comes from the host the key and the
  requests go to, and binds that host's TLS key. Live (Dec 21 2026), inference.tinfoil.sh
  answered at one address with one TLS key on every connection, its document binding that
  key; ATC's discovery named it or router-0.tinfoil.sh, another router with another key.
  Should the endpoint ever answer with another key, the pin refuses, nothing is sent, and
  the enclave is attested again.
- **The TLS key is pinned** (`TlsPin`): the router terminates TLS inside the enclave,
  and the attestation binds its key. As the handshake with the host completes, before a
  byte of the request leaves, the certificate's key must be the attested one, behind a
  proxy's tunnel too; and no request's headers go out on a connection whose key was not
  checked. A mismatch sends nothing and attests again next time. Each request has a pin
  of its own: what one handshake found is never another's.
- **Sealed post-quantum** where the document offers it: to its `hpke-pq` key (ML-KEM-768
  with X25519) by EHBP, else, only where this Python's cryptography has no ML-KEM, to its
  X25519 `hpke` key (tinfoil_v3.sealing_key); the attestation and each reply say which.
- **Freshness**: an attestation is reused no longer than the document's own deadline,
  nor sealed.MAX_AGE_SECONDS.
- **Requests**: `POST {base}/chat/completions`, sealed by EHBP, with the key and nothing
  else of ours in the clear; no preflight, no relay's headers. A reply counts only as a
  2xx EHBP opened, a stream only with its finish reason and `[DONE]`.
- **The key** goes to services.TINFOIL_KEY_ORIGIN, https://inference.tinfoil.sh:443,
  and nowhere else; the document's fetch and the listing carry none.
- **The listing** (`GET {base}/models`) is, with the document, the only unsealed request
  to the host, and goes without the key: its chat models only, their prices per million
  tokens (a reply's cost is estimated from them: Tinfoil reports none in a stream),
  context windows and reasoning efforts. `reasoning_effort` is sent only as one the
  model lists (anything else is a 400). A model gone from it is ModelRetired.
- **The prompt cache's secret** is ours, random per client and kept in memory only
  (sealed.Enclave.cache_secret).

What is not proved here: that the router hands a request only to attested model
enclaves (its published code, whose build the attestation checks, not something this
app checks), and what Tinfoil's servers see: the account, the model, timing, sizes and
cost, never the text.
"""

import hashlib
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlparse

from . import netguard, services, tinfoil_v3
from .private_ai import E2EE, Attestation, ModelRetired, PrivacyError, unsealed_words
from .sealed import (
    CACHE_SECRET_FIELD,
    CONNECT_TIMEOUT,
    INSTALL_HINT,
    REFUSED_UNREAD,
    Enclave,
    PrivateModeClient,
    Verified,
    _body,
    _error_text,
    _redirect_errors,
    _redirect_refused,
    _redirected,
    _sealing_transport,
    _unasked_coding,
    available,
    client_folders,
    data_home,
)

SERVICE = "tinfoil"
SERVICE_NAME = "Tinfoil"
# Where tinfoil 0.16.1 is, when the environment names it: the AppImage's AppRun does, to
# its own folder. (This app's own name: DA Assistant's copy names its own.)
FOLDER_VARIABLE = "DA_MEDIA_BROWSER_TINFOIL_V3"
# A source install's, in the data folder beside Privacy Mode's packages.
FOLDER_NAME = "tinfoil-v3"
# What makes that folder for a source install (this app's own, as FOLDER_VARIABLE).
INSTALL_COMMAND = "tools/install-private-mode.sh"
# A whole attestation: the document's fetch (tinfoil_v3.FETCH_SECONDS) and its check
# (tinfoil_v3.RUNNER_SECONDS) each have their own limits; this bounds them together.
ATTEMPT_SECONDS = 180.0
# Each step of the document's fetch (the whole of it: tinfoil_v3.FETCH_SECONDS).
DOCUMENT_TIMEOUT_SECONDS = 30
LISTING_TIMEOUT_SECONDS = 30
# The listing is read again after this long (a model retired meanwhile).
LISTING_MAX_AGE_SECONDS = 10 * 60
# The fields a request may carry, the router's for a direct client: nano-gpt's list
# (sealed.ALLOWED_FIELDS) less `chat_template_kwargs`, which is the relay's own
# per-family shaping. The cache secret is added after.
DIRECT_FIELDS = frozenset({
    "frequency_penalty", "logit_bias", "max_tokens", "messages", "model",
    "presence_penalty", "reasoning_effort", "response_format", "seed", "stop", "stream",
    "stream_options", "temperature", "top_p", "user",
})
# Reasoning efforts, least to most, as the listing names them.
EFFORT_SCALE = ("none", "minimal", "low", "medium", "high", "xhigh", "max")
PIN_MISMATCH = ("Tinfoil's TLS key is not the attested one: nothing was sent. The "
                "enclave is attested again before the next try.")
NOT_PINNED = ("the connection to Tinfoil was not checked against the attested TLS key, "
              "so nothing was sent")


def _host(url):
    return services.host_of(url)


def base_of(api_url):
    """Tinfoil's API base for an address as typed: its /v1 added when no path was, any
    /chat/completions typed after it taken off, the host as a request reaches it
    (lowercase, no trailing dot: what the attestation and the pin name), and no user
    name or password."""
    try:
        parsed = urlparse(str(api_url or "").strip())
        port = parsed.port
    except ValueError:
        return str(api_url or "").strip()
    path = parsed.path.rstrip("/")
    for suffix in ("/chat/completions", "/models"):
        if path.endswith(suffix):
            path = path[:-len(suffix)]
    if not path.strip("/"):
        path = "/v1"
    host = services.host_of(api_url)
    if ":" in host:
        host = f"[{host}]"
    return f"{parsed.scheme.lower()}://{host}{f':{port}' if port else ''}{path}"


def origin_of(base_url):
    """The scheme, host and port of an API base (https://inference.tinfoil.sh), where its
    V3 document is served."""
    parsed = urlparse(base_url)
    return f"{parsed.scheme}://{parsed.netloc}"


# ---- the attestation ------------------------------------------------------------------

def within(seconds, work):
    """`work` on a thread of its own, given `seconds`: what it returns, or what it
    raised, or a refusal once the time is up (the thread is left to finish on its own;
    nothing it brings is used)."""
    done = threading.Event()
    result, failure = [], []

    def run():
        try:
            result.append(work())
        except BaseException as e:      # handed back to the caller
            failure.append(e)
        finally:
            done.set()

    threading.Thread(target=run, daemon=True, name="tinfoil-attest").start()
    if not done.wait(seconds):
        raise PrivacyError(f"Tinfoil's router was not attested within {seconds / 60:g} "
                           f"minutes; nothing was sent")
    if failure:
        raise failure[0]
    return result[0]


def verifier_folder():
    """Where tinfoil 0.16.1 is: the folder the environment names (the AppImage's AppRun
    names its own), else a source install's, in the data folder beside Privacy Mode's
    packages, where INSTALL_COMMAND puts it."""
    named = os.environ.get(FOLDER_VARIABLE, "").strip()
    return Path(named) if named else Path(data_home()) / FOLDER_NAME


def not_installed(problem):
    return (f"Tinfoil's attestation cannot be checked: its V3 verifier (tinfoil "
            f"{tinfoil_v3.TINFOIL_VERSION}) is not installed ({problem}). From source, run "
            f"{INSTALL_COMMAND}; the AppImage carries its own. Nothing was sent, and "
            f"nothing falls back to the older attestation.")


class _ReadsWithin:
    """A response's socket, lent to its reader while reads_within lasts: before each
    read, the socket's timeout is set to the time left before `deadline` (no longer
    than `most`, the session's own), and a read once it has passed is refused as timed
    out. Everything else is the socket's."""

    def __init__(self, sock, deadline, most):
        self._sock, self._deadline, self._most = sock, deadline, most

    def recv_into(self, buffer, nbytes=0, flags=0):
        left = self._deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("the deadline passed")
        self._sock.settimeout(left if self._most is None else min(left, self._most))
        return self._sock.recv_into(buffer, nbytes, flags)

    def __getattr__(self, name):
        return getattr(self._sock, name)


@contextmanager
def reads_within(response, deadline):
    """While in it, each read of `response`'s connection waits no longer than the time
    left before `deadline` (a time.monotonic instant): the session's own read timeout
    is a whole step's (DOCUMENT_TIMEOUT_SECONDS), so a server that leaves a read
    hanging, or holds the end of the stream back, would keep the fetch past it.
    Every read netguard's Session makes of a streamed answer goes through http.client's
    reader of its socket (`_handle.fp`, behind netguard's own decoding where the answer
    came compressed, whose raw reader reads the socket with recv_into): its socket is
    lent to _ReadsWithin there, which sets the socket's
    timeout to the time left before each read, over TLS too. Both are put back as they
    were after, for a session used again. Without them (a stand-in session), the reads
    are the session's. The family's copy of SealedLore's reads_within, which does the
    same through httpcore's network stream; no thread of its own."""
    reader = getattr(getattr(getattr(response, "_handle", None), "fp", None), "raw", None)
    sock = getattr(reader, "_sock", None)
    if sock is None or not callable(getattr(sock, "recv_into", None)):
        yield
        return
    most = sock.gettimeout()
    reader._sock = _ReadsWithin(sock, deadline, most)
    try:
        yield
    finally:
        reader._sock = sock
        try:
            sock.settimeout(most)
        except OSError:
            pass                                # closed meanwhile: nothing to put back


def fetch_document(url, session=None):
    """The V3 document at `url`, fetched without the key through the app's own session
    (netguard.Session(): https only, no redirect followed, gzip or deflate at most),
    each step DOCUMENT_TIMEOUT_SECONDS, the body, its end included, within
    tinfoil_v3.MAX_DOCUMENT_BYTES and tinfoil_v3.FETCH_SECONDS: no read waits past the
    deadline (reads_within), whatever the server does."""
    insecure = netguard.problem(url)
    if insecure:
        raise PrivacyError(f"{insecure}; nothing was sent")
    own = session is None
    session = session or netguard.Session()
    deadline = time.monotonic() + tinfoil_v3.FETCH_SECONDS
    try:
        response = session.get(url, headers={**tinfoil_v3.FETCH_HEADERS,
                                             "User-Agent": services.USER_AGENT},
                               timeout=DOCUMENT_TIMEOUT_SECONDS, allow_redirects=False,
                               stream=True)
        try:
            if 300 <= response.status_code < 400:
                raise PrivacyError(_redirected(url, response) + "; nothing was sent")
            if response.status_code != 200:
                raise PrivacyError(f"Tinfoil's attestation document answered HTTP "
                                   f"{response.status_code}; nothing was sent")
            with reads_within(response, deadline):
                return tinfoil_v3.read_capped(response.iter_content(64 * 1024),
                                              deadline=deadline)
        finally:
            response.close()
    except tinfoil_v3.V3Error as e:
        raise PrivacyError(f"{e}; nothing was sent") from e
    except requests_errors() as e:
        raise PrivacyError(f"Tinfoil's attestation document could not be fetched: "
                           f"{unsealed_words(e, 300)}; nothing was sent") from e
    finally:
        if own:
            session.close()


def v3_verify(host, origin, cache_secret="", folder=None, session=None,
              verify=tinfoil_v3.verify):
    """Attest Tinfoil's router at `host` from its own V3 document (network; a worker
    thread): fetched from `origin` (the endpoint's scheme, host and port) for a fresh
    nonce, verified by tinfoil 0.16.1 in a process of its own on Privacy Mode's own
    packages, the key to seal to chosen (post-quantum where offered). The cache secret is
    the Enclave's and is not the attestation's: nothing is sent with it here."""
    folder = Path(folder) if folder is not None else verifier_folder()
    problem = tinfoil_v3.folder_problem(folder)
    if problem:
        raise PrivacyError(not_installed(problem))
    nonce = tinfoil_v3.new_nonce()
    document = fetch_document(tinfoil_v3.document_url(origin, nonce), session=session)
    try:
        facts = verify(document, nonce, folder, environment={}, paths=client_folders())
        key, suite = tinfoil_v3.sealing_key(facts)
    except tinfoil_v3.NotInstalled as e:
        raise PrivacyError(not_installed(str(e))) from e
    except tinfoil_v3.Rejected as e:
        raise PrivacyError(f"Tinfoil's attestation was refused ({e}); nothing was "
                           f"sent") from e
    except tinfoil_v3.V3Error as e:
        raise PrivacyError(f"Tinfoil's attestation could not be checked: its verifier "
                           f"{e}; nothing was sent") from e
    return Verified(hpke_public_key=key, enclave=host, hardware=facts.hardware,
                    measurement=measurement_words(facts),
                    release_digest=facts.code_digest, release_tag=facts.code_tag,
                    latest_release="", latest_checked=False,
                    tls_public_key=facts.tls_public_key_fp, sealing=suite,
                    expires_at=facts.freshness_expires_at)


def measurement_words(facts):
    """The registers the hardware measured, each as its name and value."""
    return ", ".join(f"{name} {value}" for name, value in sorted(facts.measurement.items()))


def v3_record(model, verified):
    """What a V3 attestation proved, as the window shows it (privacy.Attestation): the
    release, the hardware, when it was checked here and until when it holds, and the
    suite requests are sealed with. Its release is the one the document's Sigstore record
    names, pinned to the router's repository: whether it is the latest is not looked up
    on this path, which contacts Tinfoil only, so that is neither claimed nor counted
    short."""
    release = verified.release_tag or f"release {verified.release_digest[:12]}"
    holds = verified.expires_at.strftime("%Y-%m-%d %H:%M UTC")
    detail = (f"{verified.enclave} runs {tinfoil_v3.ROUTER_REPO} {release} (digest "
              f"{verified.release_digest[:12]}…), measured by {verified.hardware}; "
              f"Tinfoil's V3 attestation, checked on this computer by tinfoil "
              f"{tinfoil_v3.TINFOIL_VERSION}, holds until {holds}; sealed with "
              f"{tinfoil_v3.SUITE_WORDS[verified.sealing]}; its HPKE key sha256 "
              f"{hashlib.sha256(verified.hpke_public_key.encode()).hexdigest()[:16]}…")
    return Attestation(model=model, kind=E2EE, level="full", detail=detail,
                       enclave=verified.enclave, hardware=verified.hardware,
                       release=release, latest_release="", release_checked=True,
                       proof=verified, service=SERVICE, sealing=verified.sealing,
                       holds_until=holds)


# ---- the TLS pin ----------------------------------------------------------------------

class TlsPinMismatch(PrivacyError):
    """The host's TLS key is not the attested one, or was not checked."""


def spki_sha256(certificate_der):
    """The sha256 of a certificate's key (its SubjectPublicKeyInfo, DER), in hex: what
    Tinfoil's attestation binds, as its SDK compares it."""
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    certificate = x509.load_der_x509_certificate(certificate_der)
    key = certificate.public_key().public_bytes(Encoding.DER,
                                                PublicFormat.SubjectPublicKeyInfo)
    return hashlib.sha256(key).hexdigest()


class TlsPin:
    """For httpcore's `trace` extension: the TLS key of `host` must be `expected`,
    checked as each handshake with it completes, before anything is written on the
    connection; and no request's headers go out until one was (a CONNECT to a proxy
    excepted: it carries none of ours). Behind a proxy the handshake with the host is
    the one inside the tunnel; the proxy's own (an https proxy) is told apart by the
    name it was made for."""

    def __init__(self, host, expected):
        self.host = host.lower().rstrip(".")
        self.expected = expected.lower()
        self.checked = False
        self._making = None

    def __call__(self, event_name, info):
        if event_name.endswith(".start_tls.started"):
            self._making = str(info.get("server_hostname") or "").lower().rstrip(".")
        elif event_name.endswith(".start_tls.complete"):
            name, self._making = self._making, None
            if name and name != self.host:
                return          # a proxy's own TLS: the host's is made inside it
            self._check(info.get("return_value"))
        elif event_name.endswith(".send_request_headers.started"):
            request = info.get("request")
            if getattr(request, "method", b"") == b"CONNECT":
                return
            if not self.checked:
                raise TlsPinMismatch(NOT_PINNED)

    def _check(self, stream):
        extra = getattr(stream, "get_extra_info", None)
        ssl_object = extra("ssl_object") if callable(extra) else None
        try:
            certificate = ssl_object.getpeercert(True) if ssl_object is not None else None
            found = spki_sha256(certificate) if certificate else ""
        except Exception:       # anything unreadable is a mismatch
            found = ""
        if found != self.expected:
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    pass
            raise TlsPinMismatch(PIN_MISMATCH)
        self.checked = True


# ---- the listing ----------------------------------------------------------------------

def _price(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return None
    return float(value)


def listing_entries(data):
    """Tinfoil's `/v1/models`, its chat models only, by id: each with its prices per
    million tokens, context window and the efforts it takes (`reasoning_efforts`,
    Tinfoil's `supported_efforts`)."""
    items = data.get("data") if isinstance(data, dict) else None
    entries = {}
    for item in items or []:
        if not isinstance(item, dict) or item.get("type") != "chat":
            continue
        model_id = item.get("id")
        if not isinstance(model_id, str) or not model_id.strip():
            continue
        efforts = item.get("supported_efforts")
        efforts = [e for e in efforts if e in EFFORT_SCALE] if isinstance(efforts, list) \
            else []
        entry = {"id": model_id,
                 "name": item["name"] if isinstance(item.get("name"), str) else model_id,
                 "description": item["description"]
                 if isinstance(item.get("description"), str) else "",
                 "owned_by": "Tinfoil", "reasoning_efforts": efforts,
                 "capabilities": {"reasoning": item.get("reasoning") is True,
                                  "vision": item.get("multimodal") is True}}
        context = item.get("context_window")
        if isinstance(context, int) and not isinstance(context, bool) and context > 0:
            entry["context_length"] = context
        pricing = item.get("pricing")
        if isinstance(pricing, dict):
            prompt = _price(pricing.get("inputTokenPricePer1M"))
            completion = _price(pricing.get("outputTokenPricePer1M"))
            if prompt is not None and completion is not None:
                prices = {"prompt": prompt, "completion": completion,
                          "unit": "per_million_tokens"}
                cached = _price(pricing.get("cachedInputTokenPricePer1M"))
                if cached is not None:
                    prices["input_cache_read"] = cached
                entry["pricing"] = prices
        entries[model_id] = entry
    return entries


class Listing:
    """Tinfoil's listing, fetched without the key and kept a while. `session`: a
    requests-like Session (netguard.Session()), whose get() reads an answer only so far
    and follows no redirect."""

    def __init__(self, base_url, session=None, clock=time.monotonic):
        self.url = base_url.rstrip("/") + "/models"
        self._session = session
        self._clock = clock
        self._lock = threading.Lock()
        self._entries = None
        self._at = 0.0

    def fetch(self):
        """The chat models; PrivacyError when the listing cannot be read."""
        with self._lock:
            if self._entries is not None and \
                    0 <= self._clock() - self._at < LISTING_MAX_AGE_SECONDS:
                return dict(self._entries)
        insecure = netguard.problem(self.url)
        if insecure:
            raise PrivacyError(insecure)
        session = self._session or netguard.Session()
        try:
            # No key, nothing of ours but the fixed User-Agent: it is public.
            response = session.get(self.url, timeout=LISTING_TIMEOUT_SECONDS,
                                   allow_redirects=False,
                                   headers={"User-Agent": services.USER_AGENT})
            if response.status_code >= 300:
                raise PrivacyError(f"Tinfoil's model list answered HTTP "
                                   f"{response.status_code}")
            entries = listing_entries(response.json())
        except PrivacyError:
            raise
        except ValueError as e:
            raise PrivacyError("Tinfoil's model list was not JSON") from e
        except requests_errors() as e:
            raise PrivacyError(f"Tinfoil's model list could not be read: "
                               f"{unsealed_words(e, 300)}") from e
        finally:
            if self._session is None:
                session.close()
        with self._lock:
            self._entries, self._at = entries, self._clock()
        return dict(entries)

    def known(self):
        """The listing as last read, fetched once if never; None when it cannot be."""
        try:
            return self.fetch()
        except PrivacyError:
            return None


def requests_errors():
    """What the listing's session raises for a request that failed (requests')."""
    return netguard.RequestError


# ---- the request ----------------------------------------------------------------------

def chosen_effort(wanted, efforts):
    """The `reasoning_effort` to send: `wanted` if the model lists it, else the nearest it
    lists (the higher on a tie; "none" only when asked for), and nothing when it lists
    none or the listing is unknown: a value the model does not list is refused with a
    400."""
    if not wanted or not efforts:
        return None
    if wanted in efforts:
        return wanted
    if wanted == "none" or wanted not in EFFORT_SCALE:
        return None
    listed = [e for e in efforts if e in EFFORT_SCALE and e != "none"]
    if not listed:
        return None
    target = EFFORT_SCALE.index(wanted)
    return min(listed, key=lambda e: (abs(EFFORT_SCALE.index(e) - target),
                                      -EFFORT_SCALE.index(e)))


def direct_body(payload, efforts):
    """The body sealed to the router: its own fields, a stream with its usage, and the
    effort only as the model lists one. `payload["reasoning"]`, when llm.py sets it, is
    {"effort": ...}."""
    body = dict(payload)
    body["stream"] = True
    body["stream_options"] = {"include_usage": True}
    reasoning = body.pop("reasoning", None)
    wanted = reasoning.get("effort") if isinstance(reasoning, dict) else None
    effort = chosen_effort(str(wanted).lower() if wanted else None, efforts)
    if effort:
        body["reasoning_effort"] = effort
    else:
        body.pop("reasoning_effort", None)
    return {key: value for key, value in body.items() if key in DIRECT_FIELDS}


class TinfoilDirectClient:
    """Sends a Tinfoil model's requests sealed to Tinfoil's attested router, over a
    connection pinned to its attested TLS key. The same shape as sealed.PrivateModeClient
    (attest, accept, request, lines, finish), so a private conversation sends through
    either alike.

    `key_saved_for`: the origin the key was saved for (config key_origins), held to
    TINFOIL_KEY_ORIGIN with the address."""

    def __init__(self, api_url, api_key, key_saved_for="", request_timeout=180,
                 enclave=None, transport_factory=_sealing_transport, listing=None,
                 session=None):
        self.base = base_of(api_url)
        self.host = _host(self.base)
        insecure = netguard.problem(self.base)
        if insecure:
            raise PrivacyError(insecure)
        refused = services.tinfoil_key_refusal(self.base, key_saved_for)
        if refused:
            raise PrivacyError(refused)
        unfit = netguard.key_problem(api_key, SERVICE_NAME)
        if unfit:
            raise PrivacyError(unfit)
        if not api_key:
            raise PrivacyError("Tinfoil's models need a Tinfoil API key; nothing was sent")
        ok, message = available() if enclave is None else (True, "")
        if not ok:
            raise PrivacyError(message or INSTALL_HINT)
        self.api_key = api_key
        self.request_timeout = request_timeout
        self.enclave = enclave or Enclave(
            origin_of(self.base),
            verifier=lambda origin, secret: within(
                ATTEMPT_SECONDS, lambda: v3_verify(self.host, origin, secret,
                                                   session=session)))
        self._transport_factory = transport_factory
        self.listing = listing or Listing(self.base, session=session)
        self._client = None
        self._client_key = None
        self._attested = None
        self.reattested = None

    @property
    def endpoint(self):
        return self.base + "/chat/completions"

    def attest(self, model):
        """What the router proved, attesting it first if it has not been lately. Not yet
        a proof to seal to: the session holds it to Strict, then accept()s it."""
        return v3_record(model, self.enclave.current())

    @property
    def sealing(self):
        """The suite requests are sealed with now (tinfoil_v3.SUITES' values), or ""
        before the router has been attested."""
        return getattr(self._attested, "sealing", "") or ""

    def accept(self, attestation):
        """The session has taken `attestation`: requests may be sealed to its proof."""
        self._attested = attestation.proof

    def models(self):
        """Tinfoil's chat models, fetched without the key."""
        return self.listing.fetch()

    def check_offered(self, model):
        """Raise ModelRetired, with what is offered instead, if Tinfoil no longer lists
        `model`. A list that cannot be read claims nothing."""
        entries = self.listing.known()
        if entries is not None and model not in entries:
            raise ModelRetired(model, sorted(entries), service=SERVICE_NAME)

    def _headers(self):
        return {"Content-Type": "application/json",
                "Accept-Encoding": netguard.ACCEPT_ENCODING,
                "Accept": "text/event-stream",
                "User-Agent": services.USER_AGENT,
                "Authorization": f"Bearer {self.api_key}"}

    def _sealed_client(self, verified):
        import httpx
        route = netguard.env_proxy_for(self.endpoint)
        wanted = (verified.hpke_public_key, route)
        if self._client is None or self._client_key != wanted:
            if self._client is not None:
                self._client.close()
            self._client = httpx.Client(
                headers={"User-Agent": services.USER_AGENT},
                transport=self._transport_factory(verified.hpke_public_key, route),
                timeout=httpx.Timeout(self.request_timeout, connect=CONNECT_TIMEOUT),
                follow_redirects=False)
            self._client_key = wanted
        return self._client

    @staticmethod
    def pin_for(host, verified):
        """A fresh pin for one request, on the attestation its client was made for."""
        return TlsPin(host, verified.tls_public_key)

    @contextmanager
    def request(self, model, payload):
        """Send one sealed, streamed request; yields the open response.

        Attested first: nothing goes to the host before the router has proved what it
        is, and the pin is the attested key. Retried once, after attesting again, if the
        router says the key has rotated (a 422). Anything else is an error, and nothing
        falls back."""
        import httpx
        from ehbp import EHBPError, KeyConfigMismatchError

        model = str(model).strip()
        redirect_errors = _redirect_errors()
        for attempt in (0, 1):
            verified = self.enclave.current()
            if verified is not self._attested:
                if self.reattested is not None:
                    self.reattested(model, v3_record(model, verified))
                self._attested = verified
            entries = self.listing.known()
            if entries is not None and model not in entries:
                raise ModelRetired(model, sorted(entries), service=SERVICE_NAME)
            efforts = list((entries or {}).get(model, {}).get("reasoning_efforts") or [])
            body = direct_body({**payload, "model": model}, efforts)
            body[CACHE_SECRET_FIELD] = self.enclave.cache_secret
            client = self._sealed_client(verified)
            pin = self.pin_for(self.host, verified)
            try:
                response = client.send(
                    client.build_request("POST", self.endpoint, json=body,
                                         headers=self._headers(),
                                         extensions={"trace": pin}),
                    stream=True)
            except TlsPinMismatch:
                # Whatever answers at the host is not the enclave attested: attest
                # again before anything more is tried.
                self.enclave.invalidate(verified)
                raise
            except KeyConfigMismatchError as e:
                self.enclave.invalidate(verified)
                if attempt:
                    raise PrivacyError(f"Tinfoil's router refused our key twice: "
                                       f"{unsealed_words(e)}") from e
                continue
            except redirect_errors as e:
                # A redirect, refused by EHBP itself (from tinfoil-ehbp 0.7.1): said as one.
                raise PrivacyError(_redirect_refused(self.endpoint, e)) from e
            except EHBPError as e:
                raise PrivacyError(f"the encrypted reply could not be opened: {e}") from e
            except httpx.TimeoutException as e:
                raise PrivacyError(f"no response within {self.request_timeout} "
                                   f"seconds") from e
            except httpx.HTTPError as e:
                cause = e.__context__ or e.__cause__
                if isinstance(cause, TlsPinMismatch):
                    self.enclave.invalidate(verified)
                    raise cause from e
                raise PrivacyError(f"the sealed request failed: {e}") from e
            coding = _unasked_coding(response)
            if coding:
                response.close()
                raise PrivacyError(f"Tinfoil answered compressed as {coding}, which was "
                                   f"not asked for; it was not read")
            if response.status_code >= 400:
                try:
                    text = _error_text(_body(response, netguard.MAX_ERROR_BYTES),
                                       response.status_code)
                except (httpx.HTTPError, PrivacyError):
                    text = f"HTTP {response.status_code}"
                response.close()
                if response.status_code in (404, 400):
                    self.check_offered(model)
                raise PrivacyError(f"HTTP {response.status_code}; Tinfoil said "
                                   f"(unauthenticated, not the model): {text}")
            if not 200 <= response.status_code < 300:
                response.close()
                if 300 <= response.status_code < 400:
                    raise PrivacyError(_redirected(self.endpoint, response)
                                       + REFUSED_UNREAD)
                raise PrivacyError(f"Tinfoil answered HTTP {response.status_code} "
                                   f"instead of a sealed reply, which was refused unread")
            try:
                yield response
            finally:
                response.close()
            return
        raise PrivacyError("Tinfoil's key kept changing; nothing was sent")

    lines = staticmethod(PrivateModeClient.lines)
    finish = staticmethod(PrivateModeClient.finish)

    def close(self):
        if self._client is not None:
            self._client.close()
            self._client = None
