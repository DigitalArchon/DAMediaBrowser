# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tinfoil's own API, end-to-end encrypted (mediabrowser/core/tinfoil_direct.py). Offline.

The attestation is Tinfoil's V3 format: its document fetched from the endpoint's own host
through a stand-in session (every request recorded), verified by a stand-in for
tinfoil_v3.verify, and, where tinfoil 0.16.1 is installed (tools/install-private-mode.sh),
by the real verifier over the document recorded from inference.tinfoil.sh on Dec 21 2026
(tests/data/tinfoil/v3_document.json), as of when it was received. The runner itself is
tested in test_tinfoil_v3. tests/data/tinfoil/models.json is GET
https://inference.tinfoil.sh/v1/models (Nov 14 2026). A request goes through a mocked
transport where EHBP's would be (the sealing itself is EHBP's, tested in test_private_ai's
Sealed); the TLS pin is checked against a real TLS server on this computer. Ported from
SealedLore's tests/test_tinfoil_direct.py.
"""

import datetime as dt
import functools
import json
import os
import shutil
import socket
import ssl
import tempfile
import threading
import time
import types
import unittest
import urllib.request
from pathlib import Path
from unittest import mock

from mediabrowser.core import netguard, safejson, sealed, services, tinfoil_direct, tinfoil_v3
from mediabrowser.core import private_ai as privacy  # noqa: E402
from mediabrowser.core.netguard import Headers as CaseInsensitiveDict  # noqa: E402
from mediabrowser.core.private_ai import ModelRetired, PrivacyError  # noqa: E402
from mediabrowser.core.tinfoil_direct import (  # noqa: E402
    DIRECT_FIELDS,
    Listing,
    TinfoilDirectClient,
    TlsPin,
    TlsPinMismatch,
    chosen_effort,
    listing_entries,
    spki_sha256,
    v3_record,
    v3_verify,
    within,
)

DATA = Path(__file__).resolve().parent / "data"
MODELS = json.loads((DATA / "tinfoil" / "models.json").read_text(encoding="utf-8"))
CAPTURE = json.loads((DATA / "tinfoil" / "v3_capture.json").read_text(encoding="utf-8"))
DOCUMENT = (DATA / "tinfoil" / "v3_document.json").read_bytes()
ATTESTED_TLS_KEY = "e5db636af31d94d74871ab63d5e62ac2d34beab02032629dac2685149b7d99d7"
# What the recorded V3 document binds (test_tinfoil_v3 checks it with the real verifier).
RECORDED_TLS = "16ed4361bb04c43d56084d0c9554578858cc3a88be2ba2554d37e9e4235cd3b1"
HOST = "inference.tinfoil.sh"
ORIGIN = "https://inference.tinfoil.sh"
SDK = sealed.available()[0]


class Response:
    def __init__(self, status, body):
        self.status_code = status
        self.headers = CaseInsensitiveDict()
        self.content = json.dumps(body).encode()

    def json(self):
        return safejson.loads(self.content)

    def close(self):
        pass


class ListingSession:
    """Tinfoil's public listing, as a requests-like Session, every request recorded."""

    def __init__(self, data=MODELS, status=200):
        self.data, self.status, self.asked = data, status, []

    def get(self, url, headers=None, timeout=None, allow_redirects=True, **_kwargs):
        self.asked.append((url, dict(headers or {}), allow_redirects))
        return Response(self.status, self.data)

    def close(self):
        pass


def verified(tls=ATTESTED_TLS_KEY, enclave=HOST, sealing=tinfoil_v3.X25519, expires=None):
    return sealed.Verified(hpke_public_key="ab" * 32, enclave=enclave, hardware="AMD SEV-SNP",
                           measurement="launch 07c3b78a", release_digest="cb88bff7" * 8,
                           release_tag="v0.0.176", latest_release="", latest_checked=False,
                           tls_public_key=tls, sealing=sealing,
                           expires_at=expires or dt.datetime(2999, 1, 1,
                                                             tzinfo=dt.UTC))


def stream_body(text="Hello there."):
    return (b'data: {"id":"c1","choices":[{"delta":{"content":"' + text.encode()
            + b'"}}]}\n\n'
            b'data: {"id":"c1","choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
            b'data: [DONE]\n\n')


def direct(handler, verifier=None, listing=None, url=services.TINFOIL_BASE_URL,
           saved_for=services.TINFOIL_KEY_ORIGIN):
    """A client whose router attests as `verifier` says, its requests answered by
    `handler` where EHBP's transport would be, and no pin (pin_for stood in for: the mock
    transport makes no TLS; the pin's own tests are below)."""
    import httpx
    calls = {"verify": 0}

    def verify(origin, secret):
        calls["verify"] += 1
        calls["origin"] = origin
        return (verifier or verified)()

    client = TinfoilDirectClient(
        url, "tk-test", key_saved_for=saved_for,
        enclave=sealed.Enclave(ORIGIN, verifier=verify),
        transport_factory=lambda key, route: httpx.MockTransport(handler),
        listing=listing or Listing(services.TINFOIL_BASE_URL, session=ListingSession()))
    client.pin_for = lambda host, proof: (lambda name, info: None)
    return client, calls


PAYLOAD = {"model": "glm-5-3", "stream": True, "temperature": 0.6, "max_tokens": 300,
           "messages": [{"role": "system", "content": "Be brief."},
                        {"role": "user", "content": "The secret words."}],
           "reasoning": {"effort": "low"}, "promptCaching": {"enabled": True}}


def read(client, payload=PAYLOAD, model="glm-5-3"):
    from tests.shared_core import LLMClient
    with client.request(model, payload) as response:
        result = LLMClient._consume(client.lines(response), None, None, [])
    client.finish(result["finish_reason"], result["done"])
    return result



# ---- the attestation --------------------------------------------------------------------

class DocumentResponse:
    """A streamed answer, as netguard's session gives one."""

    def __init__(self, status, body=b"", headers=None, pieces=None):
        self.status_code = status
        self.headers = CaseInsensitiveDict(headers or {})
        self.body, self.pieces, self.closed = body, pieces, False

    def iter_content(self, size):
        if self.pieces is not None:
            yield from self.pieces
            return
        for start in range(0, len(self.body), size):
            yield self.body[start:start + size]

    def close(self):
        self.closed = True


class DocumentSession:
    """Tinfoil's host, as a requests-like Session answering every GET with `answer`,
    each request recorded."""

    def __init__(self, answer=None):
        self.answer = answer or (lambda url: DocumentResponse(200, b"the document"))
        self.asked = []

    def get(self, url, headers=None, timeout=None, allow_redirects=True, stream=False,
            **kwargs):
        self.asked.append({"url": url, "headers": dict(headers or {}), "timeout": timeout,
                           "allow_redirects": allow_redirects, "stream": stream, **kwargs})
        return self.answer(url)

    def close(self):
        pass


def facts(**changed):
    """Facts as tinfoil_v3 reads them from its process's answer."""
    said = {"tls_public_key_fp": ATTESTED_TLS_KEY, "hpke_public_key": "12" * 32,
            "hpke_public_key_format": tinfoil_v3.X25519_FORMAT, "hpke_pq_public_key": "",
            "code_digest": "ab" * 32, "code_tag": "v0.0.193",
            "config_repo": tinfoil_v3.ROUTER_REPO, "platform": "sev-snp",
            "measurement": {"launch": "cd" * 48},
            "freshness_expires_at": "2999-01-01T00:00:00Z",
            "verified_at": "2026-12-21T00:00:00Z",
            "steps": [[layer, "passed"] for layer in tinfoil_v3.LAYERS]}
    said.update(changed)
    out = json.dumps({"verified": True, "tinfoil": tinfoil_v3.TINFOIL_VERSION,
                      "facts": said}).encode()
    return tinfoil_v3._answer(out, b"", 0, tinfoil_v3.ROUTER_REPO, None)


def stand_in_folder(test):
    """A folder that passes for tinfoil 0.16.1's (tinfoil_v3.folder_problem)."""
    root = Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, root, ignore_errors=True)
    folder = root / "tinfoil-v3"
    (folder / "tinfoil" / "verifier").mkdir(parents=True)
    (folder / "tinfoil" / "verifier" / "__init__.py").write_text("", encoding="utf-8")
    info = folder / f"tinfoil-{tinfoil_v3.TINFOIL_VERSION}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text("Name: tinfoil\n", encoding="utf-8")
    return folder


class TheV3Attestation(unittest.TestCase):
    def setUp(self):
        self.folder = stand_in_folder(self)
        self.checked = []

    def verify(self, answer=None):
        """A stand-in for tinfoil_v3.verify, each call recorded."""
        def verify(document, nonce, folder, **kwargs):
            self.checked.append({"document": document, "nonce": nonce, "folder": folder,
                                 **kwargs})
            if isinstance(answer, Exception):
                raise answer
            return answer or facts()
        return verify

    def attest(self, session=None, answer=None, folder=None):
        return v3_verify(HOST, ORIGIN, "s" * 64, folder=folder or self.folder,
                         session=session or DocumentSession(), verify=self.verify(answer))

    def test_the_document_comes_from_the_endpoints_own_host_for_a_fresh_nonce_unkeyed(self):
        session = DocumentSession()
        proof = self.attest(session)
        self.attest(session)
        nonces = []
        for asked, checked in zip(session.asked, self.checked):
            url = asked["url"]
            self.assertRegex(url, r"^https://inference\.tinfoil\.sh/\.well-known/"
                                  r"tinfoil-attestation\?nonce=[0-9a-f]{64}$")
            self.assertEqual(asked["headers"], {**tinfoil_v3.FETCH_HEADERS,
                                                "User-Agent": services.USER_AGENT})
            self.assertNotIn("Authorization", asked["headers"])
            self.assertEqual((asked["allow_redirects"], asked["stream"]), (False, True))
            self.assertEqual(asked["timeout"], tinfoil_direct.DOCUMENT_TIMEOUT_SECONDS)
            self.assertEqual(checked["nonce"].hex(), url.rsplit("=", 1)[1])
            self.assertEqual(checked["document"], b"the document")
            # Its process gets none of this one's environment, and runs on Privacy
            # Mode's own packages.
            self.assertEqual(checked["environment"], {})
            self.assertEqual(checked["paths"], sealed.client_folders())
            nonces.append(checked["nonce"])
        self.assertNotEqual(nonces[0], nonces[1])
        self.assertEqual((proof.enclave, proof.tls_public_key, proof.hpke_public_key),
                         (HOST, ATTESTED_TLS_KEY, "12" * 32))
        self.assertEqual((proof.sealing, proof.release_tag, proof.hardware),
                         (tinfoil_v3.X25519, "v0.0.193", "AMD SEV-SNP"))
        self.assertEqual(proof.expires_at, dt.datetime(2999, 1, 1, tzinfo=dt.UTC))
        self.assertEqual(proof.measurement, "launch " + "cd" * 48)

    def test_nothing_else_is_contacted(self):
        """No ATC, GitHub, AMD or Intel: the document carries its collateral, and the
        "latest release" lookup is gone from this path."""
        import socket as sockets

        def nowhere(*_args, **_kwargs):
            raise AssertionError("a connection besides the document's")

        with mock.patch.object(sockets.socket, "connect", nowhere), \
                mock.patch.object(sockets, "create_connection", nowhere), \
                mock.patch("urllib.request.urlopen", nowhere):
            session = DocumentSession()
            self.attest(session)
        self.assertEqual(len(session.asked), 1)
        source = Path(tinfoil_direct.__file__).read_text(encoding="utf-8")
        for gone in ("atc.tinfoil.sh\"", "fetch_latest_release", "bundle_verify"):
            self.assertNotIn(gone, source)

    def test_without_the_verifier_nothing_is_fetched_and_it_says_what_to_run(self):
        session = DocumentSession()
        with self.assertRaises(PrivacyError) as caught:
            self.attest(session, folder=self.folder.parent / "nowhere")
        said = str(caught.exception)
        for words in ("V3 verifier (tinfoil 0.16.1) is not installed",
                      "tools/install-private-mode.sh", "Nothing was sent",
                      "nothing falls back to the older attestation"):
            self.assertIn(words, said)
        self.assertEqual((session.asked, self.checked), ([], []))
        with mock.patch.dict(os.environ, {tinfoil_direct.FOLDER_VARIABLE: str(self.folder)}):
            self.assertEqual(tinfoil_direct.verifier_folder(), self.folder)

    def test_a_document_that_does_not_hold_is_refused_and_says_why(self):
        for error, words in (
                (tinfoil_v3.Rejected("envelope: challenge nonce does not match", "envelope"),
                 r"attestation was refused \(envelope: challenge nonce"),
                (tinfoil_v3.RunnerFailed("it didn't finish within 30 s, and was stopped"),
                 "could not be checked: its verifier it didn't finish within 30 s"),
                (tinfoil_v3.NotInstalled("it ran tinfoil 0.15.0, not 0.16.1"),
                 r"is not installed \(it ran tinfoil 0.15.0")):
            with self.subTest(error=type(error).__name__), \
                    self.assertRaisesRegex(PrivacyError, words + ".*[Nn]othing was sent"):
                self.attest(answer=error)

    def test_the_fetch_follows_no_redirect_and_reads_only_so_far(self):
        for response, words in (
                (DocumentResponse(307, headers={"location": "https://elsewhere.example/a"}),
                 r"redirected \(HTTP 307\) to https://elsewhere\.example/a.*nothing was "
                 r"sent"),
                (DocumentResponse(500, b"down"), "answered HTTP 500; nothing was sent"),
                (DocumentResponse(200, pieces=[b"x" * (1024 * 1024)] * 5),
                 "larger than 4096 KB; nothing was sent")):
            with self.subTest(status=response.status_code), \
                    self.assertRaisesRegex(PrivacyError, words):
                self.attest(DocumentSession(lambda url, response=response: response))
            self.assertTrue(response.closed)
        self.assertEqual(self.checked, [])
        with self.assertRaisesRegex(PrivacyError, "https"):
            v3_verify(HOST, "http://inference.tinfoil.sh", "s", folder=self.folder,
                      session=DocumentSession(lambda url: self.fail("fetched over http")),
                      verify=self.verify())

    @unittest.skipUnless(SDK, "Tinfoil's client is not installed (tools/install-private-mode.sh)")
    def test_the_post_quantum_key_is_sealed_to_where_the_document_offers_it(self):
        try:
            from ehbp.xwing import XWingPrivateKey
            xwing = XWingPrivateKey(os.urandom(32)).to_public_bytes().hex()
        except Exception:
            self.skipTest("tinfoil-ehbp 0.8.0 with ML-KEM is not installed here")
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        x25519 = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        proof = self.attest(answer=facts(hpke_public_key=x25519, hpke_pq_public_key=xwing))
        self.assertEqual((proof.hpke_public_key, proof.sealing),
                         (xwing, tinfoil_v3.MLKEM768_X25519))

    def test_the_record_says_what_was_checked(self):
        """The release, the hardware, when it was checked here and until when it holds,
        and the suite: the window's banner, its Details and Settings' check show it."""
        expires = dt.datetime(2026, 12, 26, 20, 19, 30, tzinfo=dt.UTC)
        attestation = v3_record("Tinfoil::glm-5-3", verified(
            sealing=tinfoil_v3.MLKEM768_X25519, expires=expires))
        self.assertEqual((attestation.kind, attestation.service, attestation.release,
                          attestation.sealing, attestation.holds_until),
                         (privacy.E2EE, "tinfoil", "v0.0.176", tinfoil_v3.MLKEM768_X25519,
                          "2026-12-26 20:19 UTC"))
        self.assertEqual(attestation.headline, "End-to-end encrypted · post-quantum")
        self.assertEqual(attestation.fell_short, [])
        for words in ("Tinfoil's V3 attestation, checked on this computer by tinfoil 0.16.1",
                      "holds until 2026-12-26 20:19 UTC",
                      "sealed with ML-KEM-768 with X25519 (post-quantum)", "AMD SEV-SNP",
                      "v0.0.176"):
            self.assertIn(words, attestation.detail)
        what = privacy.what_was_attested(attestation)
        for words in ("Tinfoil's V3 attestation, checked on this computer",
                      "holds until 2026-12-26 20:19 UTC", "v0.0.176",
                      "ML-KEM-768 with X25519 (post-quantum)",
                      "pinned to its attested TLS key"):
            self.assertIn(words, what)
        x25519 = v3_record("Tinfoil::glm-5-3", verified())
        self.assertEqual(x25519.headline, "End-to-end encrypted · X25519 only")

    def test_an_attestation_is_reused_no_later_than_its_own_deadline(self):
        """Nor longer than sealed.MAX_AGE_SECONDS, whichever comes first."""
        now = [dt.datetime(2026, 12, 21, 20, 0, tzinfo=dt.UTC)]
        clock = [0.0]
        made = []

        def attest(origin, secret):
            made.append(origin)
            return verified(expires=now[0] + dt.timedelta(minutes=2))

        enclave = sealed.Enclave(ORIGIN, verifier=attest, clock=lambda: clock[0],
                                 wall=lambda: now[0])
        first = enclave.current()
        self.assertIs(enclave.current(), first)
        now[0] += dt.timedelta(minutes=3)               # past its deadline, under 5 min
        clock[0] += 3 * 60
        second = enclave.current()
        self.assertIsNot(second, first)
        clock[0] += sealed.MAX_AGE_SECONDS              # within its deadline, too old
        self.assertIsNot(enclave.current(), second)
        self.assertEqual(len(made), 3)

    @unittest.skipIf(tinfoil_v3.folder_problem(tinfoil_direct.verifier_folder()),
                     "tinfoil 0.16.1 is not installed here (tools/install-private-mode.sh)")
    def test_the_recorded_document_attests_with_the_real_verifier(self):
        """The whole path but the network: the recorded document served for its nonce,
        verified as of when it was received by tinfoil 0.16.1 on Privacy Mode's packages;
        the key it binds is the one the pin will hold the connection to."""
        received = dt.datetime.fromisoformat(CAPTURE["received_at"])
        session = DocumentSession(lambda url: DocumentResponse(200, DOCUMENT))
        with mock.patch.object(tinfoil_v3, "new_nonce",
                               lambda: bytes.fromhex(CAPTURE["nonce"])):
            proof = v3_verify(HOST, ORIGIN, "s", session=session,
                              verify=functools.partial(tinfoil_v3.verify, at=received))
        self.assertEqual((proof.tls_public_key, proof.release_tag, proof.hardware),
                         (RECORDED_TLS, "v0.0.193", "AMD SEV-SNP"))
        self.assertEqual(proof.expires_at,
                         dt.datetime(2026, 12, 26, 20, 19, 30, tzinfo=dt.UTC))
        if SDK:
            self.assertEqual(proof.sealing, tinfoil_v3.MLKEM768_X25519)
        self.assertEqual(TlsPin(HOST, proof.tls_public_key).expected, RECORDED_TLS)


class TheWholeAttemptHasItsTime(unittest.TestCase):
    def test_the_whole_attempt_has_its_time(self):
        release = threading.Event()

        def slow():
            release.wait(5)
            raise AssertionError("never used")

        with self.assertRaisesRegex(PrivacyError, "not attested within"):
            within(0.05, slow)
        release.set()
        self.assertEqual(within(1, lambda: "done"), "done")
        with self.assertRaises(KeyError):
            within(1, lambda: {}["x"])


# ---- one request ------------------------------------------------------------------------

@unittest.skipUnless(SDK, "Tinfoil's client is not installed (tools/install-private-mode.sh)")
class OneRequest(unittest.TestCase):
    def test_the_prompt_goes_to_tinfoils_own_api_with_nothing_of_nanogpts(self):
        import httpx
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200, content=stream_body())

        client, calls = direct(handler)
        result = read(client)
        self.assertEqual(result["text"], "Hello there.")
        self.assertEqual(calls["origin"], ORIGIN)
        request = seen[0]
        self.assertEqual(str(request.url), "https://inference.tinfoil.sh/v1/chat/completions")
        self.assertEqual(request.headers["authorization"], "Bearer tk-test")
        self.assertFalse([name for name in request.headers
                          if name.lower().startswith(("x-nanogpt", "x-tinfoil", "x-query"))])
        body = json.loads(request.content)
        self.assertEqual((body["model"], body["temperature"], body["stream"]),
                         ("glm-5-3", 0.6, True))
        self.assertEqual(body["stream_options"], {"include_usage": True})
        self.assertEqual(body[sealed.CACHE_SECRET_FIELD], client.enclave.cache_secret)
        self.assertLessEqual(set(body) - {sealed.CACHE_SECRET_FIELD}, DIRECT_FIELDS)
        self.assertNotIn("chat_template_kwargs", body)
        self.assertNotIn("promptCaching", body)
        self.assertEqual(body["reasoning_effort"], "low")

    def test_a_key_mismatch_is_attested_again_and_sent_once_more(self):
        import httpx
        from ehbp import KeyConfigMismatchError
        answers = [KeyConfigMismatchError("rotated"), httpx.Response(200, content=stream_body())]

        def handler(request):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        client, calls = direct(handler)
        self.assertEqual(read(client)["text"], "Hello there.")
        self.assertEqual(calls["verify"], 2)

    def test_a_reply_the_enclave_did_not_seal_is_refused(self):
        import httpx
        for status, why in ((302, "redirected"), (500, "HTTP 500"),
                            (401, "Tinfoil said \\(unauthenticated, not the model\\)")):
            with self.subTest(status=status):
                client, _calls = direct(lambda request: httpx.Response(
                    status, headers={"location": "https://elsewhere.example/"},
                    content=b'{"error": "no"}'))
                with self.assertRaisesRegex(PrivacyError, why):
                    read(client)

    @unittest.skipUnless(SDK, "Tinfoil's client is not installed here")
    def test_a_redirect_through_the_real_ehbp_is_said_as_a_redirect(self):
        """Through the transport the app uses (sealed._sealing_transport, tinfoil-ehbp
        0.7.1 under it) against a server that answers 307: a redirect, where it pointed,
        refused unread. 0.7.1 alone said "the encrypted reply could not be opened"
        (until Dec 2026). From DA Assistant's 420ff8c."""
        import dataclasses

        import httpx
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from ehbp import EHBPTransport

        from tests.test_private_ai import redirecting_server
        key = X25519PrivateKey.generate().public_key().public_bytes_raw().hex()
        attested = lambda: dataclasses.replace(verified(), hpke_public_key=key)  # noqa: E731
        url, seen = redirecting_server(self.addCleanup)
        client, _calls = direct(None, verifier=attested)
        client._transport_factory = sealed._sealing_transport
        with mock.patch.object(TinfoilDirectClient, "endpoint", url), \
                self.assertRaisesRegex(PrivacyError, r"redirected \(HTTP 307\) to "
                                       r"https://elsewhere\.example/next\. Nothing was "
                                       r"sent there.* The sealed request was refused "
                                       r"unread$") as caught:
            read(client)
        self.assertNotIn("could not be opened", str(caught.exception))
        self.assertEqual(len(seen), 1)

        # And where EHBP refuses it first, on a transport without the app's own check.
        client, _calls = direct(None, verifier=attested)
        client._transport_factory = lambda key, route: EHBPTransport.from_public_key_hex(
            key, inner=httpx.MockTransport(lambda request: httpx.Response(
                307, headers={"location": "https://elsewhere.example/next"},
                content=stream_body())))
        with self.assertRaisesRegex(PrivacyError, r"redirected \(HTTP 307\).* The sealed "
                                                  r"request was refused unread$") as caught:
            read(client)
        self.assertNotIn("could not be opened", str(caught.exception))

    def test_a_stream_without_its_end_is_refused(self):
        import httpx
        client, _calls = direct(lambda request: httpx.Response(
            200, content=b'data: {"choices":[{"delta":{"content":"Hi"}}]}\n\n'))
        with self.assertRaisesRegex(PrivacyError, "ended before it was complete"):
            read(client)

    def test_a_model_gone_from_the_list_is_retired_with_what_is_offered(self):
        client, _calls = direct(lambda request: self.fail("sent a retired model"))
        with self.assertRaises(ModelRetired) as caught:
            read(client, model="gone-model")
        self.assertIn("Tinfoil", str(caught.exception))
        self.assertIn("glm-5-3", caught.exception.offered)

    def test_the_key_goes_to_tinfoils_api_alone(self):
        for url, saved, why in (("https://router-0.tinfoil.sh/v1", "", "not Tinfoil's API"),
                                ("https://inference.tinfoil.sh.evil.example/v1", "",
                                 "not Tinfoil's API"),
                                ("http://inference.tinfoil.sh/v1", "", "https"),
                                (services.TINFOIL_BASE_URL, "https://nano-gpt.com:443",
                                 "saved for https://nano-gpt.com:443")):
            with self.subTest(url=url, saved=saved), \
                    self.assertRaisesRegex(PrivacyError, why):
                TinfoilDirectClient(url, "tk-test", key_saved_for=saved,
                                    enclave=sealed.Enclave(ORIGIN, verifier=verified))

    def test_an_address_typed_any_way_is_tinfoils_own_api(self):
        for typed in ("https://inference.tinfoil.sh", "https://inference.tinfoil.sh/v1/",
                      "https://INFERENCE.tinfoil.sh/v1/chat/completions",
                      "https://inference.tinfoil.sh./v1"):
            with self.subTest(typed=typed):
                client = TinfoilDirectClient(typed, "tk-test",
                                             enclave=sealed.Enclave(ORIGIN,
                                                                    verifier=verified))
                self.assertEqual(client.endpoint,
                                 "https://" + client.host + "/v1/chat/completions")
                self.assertEqual(client.host, HOST)

    def test_a_request_with_no_pin_sends_nothing(self):
        import httpx
        sent = []
        client, _calls = direct(lambda request: sent.append(request))
        del client.pin_for      # the real pin: the mock transport makes no handshake

        class NoTls(httpx.MockTransport):
            def handle_request(self, request):
                request.extensions["trace"]("http11.send_request_headers.started",
                                            {"request": request})
                sent.append(request)
                return httpx.Response(200, content=stream_body())

        client._transport_factory = lambda key, route: NoTls(lambda r: None)
        with self.assertRaisesRegex(PrivacyError, "not checked against the attested TLS"):
            read(client)
        self.assertEqual(sent, [])


class TheListing(unittest.TestCase):
    def test_the_listing_is_fetched_without_the_key_and_read_as_the_apps_shape(self):
        session = ListingSession()
        entries = Listing(services.TINFOIL_BASE_URL, session=session).fetch()
        url, headers, followed = session.asked[0]
        self.assertEqual(url, "https://inference.tinfoil.sh/v1/models")
        self.assertNotIn("Authorization", headers)
        self.assertFalse(followed)
        self.assertEqual(entries, listing_entries(MODELS))
        self.assertTrue(all(model["owned_by"] == "Tinfoil" for model in entries.values()))
        glm = entries["glm-5-3"]
        self.assertIn("pricing", glm)
        self.assertEqual(glm["pricing"]["unit"], "per_million_tokens")
        self.assertTrue(glm["reasoning_efforts"])

    def test_a_listing_that_cannot_be_read_says_so(self):
        with self.assertRaisesRegex(PrivacyError, "HTTP 503"):
            Listing(services.TINFOIL_BASE_URL, session=ListingSession(status=503)).fetch()
        self.assertIsNone(Listing(services.TINFOIL_BASE_URL,
                                  session=ListingSession(status=503)).known())

    def test_only_an_effort_the_model_lists_is_sent(self):
        self.assertEqual(chosen_effort("medium", ["low", "high", "max"]), "high")
        self.assertEqual(chosen_effort("low", ["low", "high"]), "low")
        self.assertIsNone(chosen_effort("none", ["low", "high"]))
        self.assertEqual(chosen_effort("none", ["none", "low"]), "none")
        self.assertIsNone(chosen_effort("high", []))
        self.assertIsNone(chosen_effort("high", None))
        self.assertIsNone(chosen_effort("bogus", ["low"]))
        body = tinfoil_direct.direct_body({**PAYLOAD, "reasoning": {"effort": "xhigh"}},
                                          ["low", "medium", "high"])
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertNotIn("reasoning_effort",
                         tinfoil_direct.direct_body(PAYLOAD, []))


# ---- the TLS pin, against a real TLS server ---------------------------------------------

def self_signed(name):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, name)])
    certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                   .public_key(key.public_key()).serial_number(1)
                   .not_valid_before(dt.datetime(2020, 1, 1, tzinfo=dt.UTC))
                   .not_valid_after(dt.datetime(2040, 1, 1, tzinfo=dt.UTC))
                   .add_extension(x509.SubjectAlternativeName([x509.DNSName(name)]), False)
                   .sign(key, hashes.SHA256()))
    pem = certificate.public_bytes(serialization.Encoding.PEM)
    key_pem = key.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
    return certificate, pem, key_pem


class TlsServer:
    """A TLS server on this computer answering every request with a stream, and
    recording every byte it is sent after the handshake.

    It reads each request whole, its body too, before it answers: a socket closed
    with bytes of the request still unread sends a reset rather than a close, and
    a reset that reaches the client before it has read the answer throws the
    answer away ("Server disconnected without sending a response", about one run
    in ten)."""

    def __init__(self):
        self.certificate, pem, key_pem = self_signed("localhost")
        folder = tempfile.mkdtemp(prefix="tls-pin-")
        self.ca = os.path.join(folder, "cert.pem")
        key_file = os.path.join(folder, "key.pem")
        with open(self.ca, "wb") as f:
            f.write(pem)
        with open(key_file, "wb") as f:
            f.write(key_pem)
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(self.ca, key_file)
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.received = bytearray()
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            try:
                with self.context.wrap_socket(raw, server_side=True) as conn:
                    conn.settimeout(2)
                    data = b""
                    while b"\r\n\r\n" not in data:
                        piece = conn.recv(65536)
                        if not piece:
                            break
                        data += piece
                    head, _, body = data.partition(b"\r\n\r\n")
                    length = next((int(line.split(b":", 1)[1]) for line in head.split(b"\r\n")
                                   if line.lower().startswith(b"content-length:")), 0)
                    while len(body) < length:
                        piece = conn.recv(65536)
                        if not piece:
                            break
                        body += piece
                        data += piece
                    self.received += data
                    if data:
                        body = stream_body()
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n"
                                     b"Content-Length: " + str(len(body)).encode()
                                     + b"\r\n\r\n" + body)
            except (OSError, ssl.SSLError):
                pass

    def close(self):
        self.listener.close()

    @property
    def key(self):
        from cryptography.hazmat.primitives.serialization import Encoding
        return spki_sha256(self.certificate.public_bytes(Encoding.DER))


@unittest.skipUnless(SDK, "httpx comes with Tinfoil's client (tools/install-private-mode.sh)")
class TheTlsPin(unittest.TestCase):
    def setUp(self):
        self.server = TlsServer()
        self.addCleanup(self.server.close)

    def send(self, expected):
        import httpx
        context = ssl.create_default_context(cafile=self.server.ca)
        with httpx.Client(transport=httpx.HTTPTransport(verify=context)) as client:
            request = client.build_request(
                "POST", f"https://localhost:{self.server.port}/v1/chat/completions",
                content=b"the secret words",
                extensions={"trace": TlsPin("localhost", expected)})
            return client.send(request)

    def test_a_tls_key_that_is_not_the_attested_one_gets_not_one_byte(self):
        with self.assertRaises(TlsPinMismatch):
            self.send("00" * 32)
        self.assertEqual(bytes(self.server.received), b"")

    def test_the_attested_tls_key_lets_the_request_go(self):
        response = self.send(self.server.key)
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"POST /v1/chat/completions", bytes(self.server.received))

    def test_no_request_goes_on_a_connection_whose_key_was_not_checked(self):
        pin = TlsPin("inference.tinfoil.sh", ATTESTED_TLS_KEY)
        request = types.SimpleNamespace(method=b"POST")
        with self.assertRaisesRegex(TlsPinMismatch, "not checked"):
            pin("http11.send_request_headers.started", {"request": request})
        # A CONNECT to a proxy carries nothing of ours, and is let through.
        pin("http11.send_request_headers.started",
            {"request": types.SimpleNamespace(method=b"CONNECT")})
        # A proxy's own TLS is told apart by the name it was made for.
        pin("connection.start_tls.started", {"server_hostname": "proxy.example"})
        pin("connection.start_tls.complete", {"return_value": None})
        self.assertFalse(pin.checked)


# ---- the document's fetch keeps to its deadline, against a real server ------------------

class HoldingServer:
    """A server on this computer, plain or TLS, that answers each request on a connection
    with `heads` in turn (one per request) and then holds the connection open, sending
    nothing more, until released."""

    def __init__(self, *heads, tls=False):
        self.heads = list(heads)
        self.released = threading.Event()
        self.served = 0
        self.context = None
        if tls:
            _certificate, pem, key_pem = self_signed("localhost")
            folder = tempfile.mkdtemp(prefix="v3-fetch-")
            self.cleanup = lambda: shutil.rmtree(folder, ignore_errors=True)
            self.ca = os.path.join(folder, "cert.pem")
            key_file = os.path.join(folder, "key.pem")
            with open(self.ca, "wb") as f:
                f.write(pem)
            with open(key_file, "wb") as f:
                f.write(key_pem)
            self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            self.context.load_cert_chain(self.ca, key_file)
        else:
            self.cleanup = lambda: None
        self.listener = socket.create_server(("127.0.0.1", 0))
        host = "localhost" if tls else "127.0.0.1"         # the certificate's name
        self.url = (f"{'https' if tls else 'http'}://{host}:{self.listener.getsockname()[1]}"
                    f"/.well-known/tinfoil-attestation")
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        try:
            raw, _ = self.listener.accept()
        except OSError:
            return
        try:
            conn = self.context.wrap_socket(raw, server_side=True) if self.context else raw
            with conn:
                data = b""
                for head in self.heads:
                    while b"\r\n\r\n" not in data:
                        piece = conn.recv(65536)
                        if not piece:
                            return
                        data += piece
                    data = data.split(b"\r\n\r\n", 1)[1]
                    conn.sendall(head)
                    self.served += 1
                self.released.wait(10)          # the rest held back
        except (OSError, ssl.SSLError):
            pass

    def close(self):
        self.released.set()
        self.listener.close()
        self.cleanup()


# Sent in part, the rest held back; whole, but the end of the stream held back, as a
# chunked reply without its last chunk and as one that ends when the connection does.
# And this app's own: sent compressed, in part, which netguard decodes itself (_Decoded)
# in front of http.client's reader.
HELD_BACK = {
    "the rest": b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n" + b"{" * 10,
    "the last chunk": b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n",
    "the close": b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n{}",
    "the rest, compressed": (b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n"
                             b"Content-Length: 100\r\n\r\n" + b"\x1f\x8b\x08\x00" + b"\x00" * 6),
}


class TheDocumentsFetchKeepsToItsDeadline(unittest.TestCase):
    """Tinfoil's V3 document is fetched within tinfoil_v3.FETCH_SECONDS, its end
    included. The deadline was checked only as each chunk arrived: a server that sent
    part of the document and held the rest, or held back the end of the stream, kept
    the fetch for the session's own read timeout, a whole step's
    (DOCUMENT_TIMEOUT_SECONDS), and took a stream whose end came late. From DA
    Assistant's tests (7cef5ea), on this app's netguard.Session, which is urllib's."""

    def setUp(self):
        for module, name, value in ((tinfoil_v3, "FETCH_SECONDS", 0.5),
                                    (tinfoil_direct, "DOCUMENT_TIMEOUT_SECONDS", 5)):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def serve(self, *heads, tls=False):
        """A HoldingServer, and netguard's Session to fetch from it with: its own
        transport (proxy rules, refused redirects), trusting the server's certificate."""
        server = HoldingServer(*heads, tls=tls)
        self.addCleanup(server.close)
        handlers = [netguard._LocalDirect(), netguard._GuardedRedirects()]
        if tls:
            handlers.append(urllib.request.HTTPSHandler(
                context=ssl.create_default_context(cafile=server.ca)))
        opener = urllib.request.build_opener(*handlers)
        patcher = mock.patch.object(netguard, "_transport",
                                    lambda request, timeout: opener.open(request,
                                                                         timeout=timeout))
        patcher.start()
        self.addCleanup(patcher.stop)
        session = netguard.Session()
        self.addCleanup(session.close)
        return server, session

    def test_a_server_that_holds_back_the_document_or_its_end_is_left_at_the_deadline(self):
        for tls in (False, True):
            for what, head in HELD_BACK.items():
                with self.subTest(tls=tls, held=what):
                    server, session = self.serve(head, tls=tls)
                    started = time.monotonic()
                    with self.assertRaisesRegex(PrivacyError, "in time.*nothing was sent"):
                        tinfoil_direct.fetch_document(server.url, session=session)
                    self.assertLess(time.monotonic() - started, 2.5)

    def test_a_session_used_again_after_a_fetch_reads_as_it_did(self):
        """The reads of a fetch are kept to its deadline only while it lasts: the same
        session's next request, the deadline long gone, reads as the session does. (This
        app's Session keeps no connection: the next request is the next server's.)"""
        whole = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
        server, session = self.serve(whole)
        self.assertEqual(tinfoil_direct.fetch_document(server.url, session=session), b"{}")
        time.sleep(0.6)                         # past the fetch's deadline
        again, _session = self.serve(whole)
        self.assertEqual(session.get(again.url, timeout=5).content, b"{}")

    def test_each_read_waits_only_the_time_left_and_the_socket_is_put_back(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        self.addCleanup(theirs.close)
        ours.settimeout(30)
        reader = ours.makefile("rb")
        self.addCleanup(reader.close)
        # As netguard's StreamedResponse holds it: _handle (http.client's response, or
        # netguard's decoding in front of it).fp.
        response = types.SimpleNamespace(_handle=types.SimpleNamespace(fp=reader))
        theirs.sendall(b"ab")
        started = time.monotonic()
        with tinfoil_direct.reads_within(response, time.monotonic() + 0.3):
            self.assertEqual(reader.read1(2), b"ab")
            with self.assertRaises(TimeoutError):
                reader.read1(10)                # nothing more comes
        self.assertLess(time.monotonic() - started, 2)
        self.assertIs(reader.raw._sock, ours)
        self.assertEqual(ours.gettimeout(), 30)

    def test_a_session_without_a_socket_reads_as_it_does(self):
        response = types.SimpleNamespace()
        with tinfoil_direct.reads_within(response, time.monotonic() + 0.3):
            pass


if __name__ == "__main__":
    unittest.main()
