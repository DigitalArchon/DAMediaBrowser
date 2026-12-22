# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""Tinfoil's V3 attestation, verified in a process of its own
(mediabrowser/core/tinfoil_v3.py, SealedLore's canonical copy). From DA Assistant's
tests/test_tinfoil_v3.py (705d2d8), which is from SealedLore's.

The runner's contract is tested on a stand-in `tinfoil.verifier` in a folder made here,
so every way it can go (an answer, a refusal, a crash, a hang, a lie) is met on any
machine. The real tinfoil 0.16.1, where it is installed (tools/install-private-mode.sh;
DA_MEDIA_BROWSER_TINFOIL_V3 may name its folder), verifies a real V3 document recorded from
inference.tinfoil.sh on Dec 21 2026 (tests/data/tinfoil/v3_document.json), as of when it
was received, on Privacy Mode's own packages (sealed.client_folders) as the app runs it.
Nothing here uses the network."""

import ast
import datetime as dt
import json
import os
import re
import shutil
import sys
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path

from mediabrowser.core import sealed, tinfoil_v3
from mediabrowser.core.tinfoil_v3 import (
    MLKEM768_X25519,
    X25519,
    NotInstalled,
    Rejected,
    RunnerFailed,
)

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tests" / "data"
PACKAGING = ROOT / "packaging"
CAPTURE = json.loads((DATA / "tinfoil" / "v3_capture.json").read_text(encoding="utf-8"))
DOCUMENT = (DATA / "tinfoil" / "v3_document.json").read_bytes()
NONCE = bytes.fromhex(CAPTURE["nonce"])
RECEIVED = dt.datetime.fromisoformat(CAPTURE["received_at"])
# What the recorded document proves (checked below by the real verifier).
RECORDED_TLS = "16ed4361bb04c43d56084d0c9554578858cc3a88be2ba2554d37e9e4235cd3b1"
RECORDED_DIGEST = "6b25ed9c0d992f7f61a825a50c1b122573bfebf96aad26e457f2816409ea5792"
RECORDED_LAUNCH = ("3f06cc930718c35a1cb161841a35d85aab02778d0126c577dddd1b98e70a1d07"
                   "6991db84c5414f6c62a355f3f12320b0")
# tinfoil 0.16.1's wheel, as PyPI serves it (Dec 9 2026), and what its metadata asks for.
WHEEL_SHA256 = "182d89b41f2e7ef722ee42850f068010e34470c88a512d4fc0bcdc68d97ccef3"
REQUIRES_DIST = ["cryptography>=48", "httpx>=0.28", "rfc3161-client>=1.0.7",
                 "sigstore-models>=0.0.6", "tinfoil-ehbp>=0.8.0",
                 "openai>=3.26.0; extra == 'openai'"]

# A stand-in for tinfoil.verifier: what it does is FAKE_MODE's (the child's environment is
# only what the parent gives it).
FAKE_VERIFIER = '''
import os, sys, time
from dataclasses import dataclass

CRYPTO_MATERIAL_ID_TLS = "tls"
CRYPTO_MATERIAL_ID_HPKE = "hpke"
CRYPTO_MATERIAL_ID_HPKE_PQ = "hpke-pq"


class VerifyError(Exception):
    pass


class UsageError(VerifyError):
    pass


class VerificationError(VerifyError):
    def __init__(self, layer, message):
        super().__init__(f"{layer}: {message}")
        self.layer, self.message = layer, message


@dataclass
class Pin:
    repo: str = ""


@dataclass
class Item:
    id: str
    format: str
    data: str


FORMATS = {
    "tls": "https://tinfoil.sh/key/spki-fp-sha256/v1",
    "hpke": "https://tinfoil.sh/key/x25519-hpke/v1",
    "hpke-pq": "https://tinfoil.sh/key/mlkem768-x25519-hpke/v1",
}


class Facts:
    def __init__(self, items):
        self.crypto_material = items
        self.code_digest = "ab" * 32
        self.code_tag = "v9.9.9"
        self.config_repo = "tinfoilsh/confidential-model-router"

    def _item(self, id):
        found = [i.data for i in self.crypto_material if i.id == id and i.format == FORMATS[id]]
        return found[0] if found else None

    @property
    def tls_public_key_fp(self):
        return self._item("tls")

    @property
    def hpke_public_key(self):
        return self._item("hpke")

    @property
    def hpke_public_key_format(self):
        return FORMATS["hpke"] if self.hpke_public_key else None

    @property
    def hpke_pq_public_key(self):
        return self._item("hpke-pq")


LAYERS = ("envelope", "provenance", "quote", "policy")


class Report:
    def __init__(self, facts, at):
        self.verified_facts, self.at = facts, at

    def to_dict(self):
        return {
            "steps": [{"layer": l, "status": "passed"} for l in LAYERS],
            "verified_facts": {
                "enclave_measurement": {"platform": "sev-snp", "launch": "cd" * 48},
                "freshness_expires_at": os.environ.get("FAKE_EXPIRES", "2999-01-01T00:00:00Z"),
            },
            "metadata": {"verified_at": self.at},
            # Where each package the verifier ran on came from.
            "loaded": {name: getattr(sys.modules.get(name), "__file__", None)
                       for name in ("cryptography", "only_here")},
        }


class Verifier:
    def verify_v3(self, doc, nonce, pin):
        return self._verify(doc, nonce, pin, "2026-12-21T20:20:53Z")

    def verify_v3_at(self, doc, nonce, pin, at):
        if at.tzinfo is None:
            raise UsageError("a naive time")
        return self._verify(doc, nonce, pin, at.isoformat())

    def _verify(self, doc, nonce, pin, at):
        mode = os.environ.get("FAKE_MODE", "pass")
        if mode == "sleep":
            time.sleep(60)
        if mode == "crash":
            raise RuntimeError("the verifier fell over")
        if mode == "garbage":
            sys.stdout.write("not an answer")
            sys.stdout.flush()
            os._exit(0)
        if doc != b"the document" or nonce != bytes(range(32)):
            raise VerificationError("envelope", "challenge nonce does not match")
        if pin.repo != "tinfoilsh/confidential-model-router":
            raise VerificationError("provenance", "another repository")
        items = [Item("tls", FORMATS["tls"], "ef" * 32), Item("hpke", FORMATS["hpke"], "12" * 32)]
        if mode == "pq":
            items.append(Item("hpke-pq", FORMATS["hpke-pq"], "34" * 1216))
        if mode == "pq-in-another-format":
            items.append(Item("hpke-pq", FORMATS["hpke"], "34" * 32))
        if mode == "no-tls":
            items = items[1:]
        return Report(Facts(items), at)
'''


def stand_in(root):
    """A folder as tools/install-private-mode.sh makes one, with the stand-in."""
    folder = Path(root) / "tinfoil-v3"
    (folder / "tinfoil" / "verifier").mkdir(parents=True)
    (folder / "tinfoil" / "__init__.py").write_text("", encoding="utf-8")
    (folder / "tinfoil" / "verifier" / "__init__.py").write_text(FAKE_VERIFIER,
                                                                 encoding="utf-8")
    info = folder / f"tinfoil-{tinfoil_v3.TINFOIL_VERSION}.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: tinfoil\nVersion: "
                                   f"{tinfoil_v3.TINFOIL_VERSION}\n", encoding="utf-8")
    return folder


def run(folder, mode="pass", **kwargs):
    environment = {"FAKE_MODE": mode, **kwargs.pop("environment", {})}
    return tinfoil_v3.verify(b"the document", bytes(range(32)), folder,
                             environment=environment, **kwargs)


def answer(**facts):
    base = {
        "tls_public_key_fp": "ef" * 32,
        "hpke_public_key": "12" * 32,
        "hpke_public_key_format": tinfoil_v3.X25519_FORMAT,
        "hpke_pq_public_key": "",
        "code_digest": "ab" * 32,
        "code_tag": "v1",
        "config_repo": tinfoil_v3.ROUTER_REPO,
        "platform": "tdx",
        "measurement": {"mrtd": "aa" * 48, "rtmr3": "bb" * 48},
        "freshness_expires_at": "2999-01-01T00:00:00Z",
        "verified_at": "2026-12-21T00:00:00Z",
        "steps": [[layer, "passed"] for layer in tinfoil_v3.LAYERS],
    }
    base.update(facts)
    said = {"verified": True, "tinfoil": tinfoil_v3.TINFOIL_VERSION, "facts": base}
    return json.dumps(said).encode()


def read(out, at=None):
    return tinfoil_v3._answer(out, b"", 0, tinfoil_v3.ROUTER_REPO, at)


class FolderCase(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        self.folder = stand_in(self.root)


class TheRunner(FolderCase):
    def test_the_verifier_runs_in_a_process_of_its_own_and_answers(self):
        facts = run(self.folder)
        self.assertEqual((facts.tls_public_key_fp, facts.hpke_public_key),
                         ("ef" * 32, "12" * 32))
        self.assertEqual(facts.hpke_public_key_format, tinfoil_v3.X25519_FORMAT)
        self.assertEqual((facts.hpke_pq_public_key, facts.code_tag), ("", "v9.9.9"))
        self.assertEqual((facts.platform, facts.hardware), ("sev-snp", "AMD SEV-SNP"))
        self.assertEqual(facts.measurement, {"launch": "cd" * 48})
        self.assertEqual(facts.steps, tuple((layer, "passed") for layer in tinfoil_v3.LAYERS))
        self.assertEqual(facts.freshness_expires_at,
                         dt.datetime(2999, 1, 1, tzinfo=dt.UTC))
        self.assertEqual(facts.report["metadata"]["verified_at"], "2026-12-21T20:20:53Z")
        self.assertEqual(run(self.folder, "pq").hpke_pq_public_key, "34" * 1216)

    def test_folders_of_the_apps_own_packages_come_after_the_verifiers(self):
        """This app's packages are in Privacy Mode's own folder, not in its Python's
        site-packages: it is on the child's path after the verifier's folder, so the
        relay's tinfoil 0.15 there never stands in for 0.16.1."""
        packages = Path(self.root) / "packages"
        (packages / "tinfoil" / "verifier").mkdir(parents=True)
        (packages / "tinfoil" / "__init__.py").write_text("", encoding="utf-8")
        (packages / "tinfoil" / "verifier" / "__init__.py").write_text(
            "raise SystemExit('the wrong tinfoil')", encoding="utf-8")
        (packages / "only_here.py").write_text("SEEN = True\n", encoding="utf-8")
        verifier = self.folder / "tinfoil" / "verifier" / "__init__.py"
        verifier.write_text("import only_here\n" + verifier.read_text(encoding="utf-8"),
                            encoding="utf-8")
        facts = run(self.folder, paths=[packages])
        self.assertEqual(facts.code_tag, "v9.9.9")
        self.assertEqual(Path(facts.report["loaded"]["only_here"]).parent, packages.resolve())
        with self.assertRaisesRegex(NotInstalled, "couldn't be loaded"):
            run(self.folder)

    def test_the_apps_packages_come_before_the_systems(self):
        """From source the app may run on a Python whose packages hold another
        cryptography (Ubuntu 24.04's is 41, without ML-KEM): the one in Privacy Mode's own
        folder is the one the verifier's process loads."""
        packages = Path(self.root) / "packages"
        (packages / "cryptography").mkdir(parents=True)
        (packages / "cryptography" / "__init__.py").write_text("OURS = True\n",
                                                               encoding="utf-8")
        verifier = self.folder / "tinfoil" / "verifier" / "__init__.py"
        verifier.write_text("import cryptography\n" + verifier.read_text(encoding="utf-8"),
                            encoding="utf-8")
        facts = run(self.folder, paths=[packages], python=sys.executable)
        self.assertEqual(Path(facts.report["loaded"]["cryptography"]).parent,
                         (packages / "cryptography").resolve())

    def test_a_recorded_document_is_checked_as_of_when_it_was_received(self):
        facts = run(self.folder, at=RECEIVED)
        self.assertEqual(facts.verified_at, RECEIVED)
        with self.assertRaisesRegex(ValueError, "time zone"):
            run(self.folder, at=dt.datetime(2026, 12, 21))

    def test_a_refusal_names_the_step_that_refused(self):
        with self.assertRaises(Rejected) as refused:
            tinfoil_v3.verify(b"another", bytes(range(32)), self.folder)
        self.assertEqual(refused.exception.layer, "envelope")
        self.assertIn("nonce does not match", str(refused.exception))
        with self.assertRaisesRegex(Rejected, "provenance: another repository"):
            run(self.folder, repo="someone/else")

    def test_keys_the_sdk_would_refuse_are_refused(self):
        with self.assertRaisesRegex(Rejected, '"hpke-pq" item'):
            run(self.folder, "pq-in-another-format")
        with self.assertRaisesRegex(Rejected, 'no "tls" key'):
            run(self.folder, "no-tls")

    def test_a_verifier_past_its_time_is_killed_and_not_waited_for(self):
        started = time.monotonic()
        with self.assertRaisesRegex(RunnerFailed, "didn't finish within 0.5 s"):
            run(self.folder, "sleep", seconds=0.5)
        self.assertLess(time.monotonic() - started, 0.5 + tinfoil_v3.KILL_WAIT_SECONDS + 2)

    def test_a_crash_or_a_stray_answer_is_the_runner_failing(self):
        with self.assertRaisesRegex(RunnerFailed,
                                    "status 1: RuntimeError: the verifier fell over"):
            run(self.folder, "crash")
        with self.assertRaisesRegex(RunnerFailed, "wasn't JSON"):
            run(self.folder, "garbage")

    def test_a_missing_or_mixed_folder_is_not_installed(self):
        with self.assertRaisesRegex(NotInstalled, "holds no tinfoil.verifier"):
            tinfoil_v3.verify(b"d", bytes(32), Path(self.root) / "nowhere")
        self.assertTrue(tinfoil_v3.folder_problem(None) and tinfoil_v3.folder_problem(""))
        (self.folder / "tinfoil-0.15.0.dist-info").mkdir()
        self.assertIn("another tinfoil too", tinfoil_v3.folder_problem(self.folder))
        for info in self.folder.glob("*.dist-info"):
            if (info / "METADATA").exists():
                (info / "METADATA").unlink()
        self.assertIn("holds no tinfoil 0.16.1", tinfoil_v3.folder_problem(self.folder))


class WhatItSaysIsCheckedAgain(unittest.TestCase):
    def test_what_the_child_says_is_checked_again(self):
        """Its facts are never trusted for their shape: a step not passed, another
        repository, a key of the wrong length or format, a deadline gone."""
        self.assertEqual(read(answer()).hardware, "Intel TDX")
        refusals = {
            "not every step passed": answer(steps=[["envelope", "passed"],
                                                   ["quote", "skipped"]]),
            "not every step": answer(steps=[["envelope", "passed"]]),
            "release is from someone/else": answer(config_repo="someone/else"),
            "hpke_public_key isn't": answer(hpke_public_key="12" * 31),
            "names no known KEM": answer(hpke_public_key_format="https://example/other"),
            "hpke_pq_public_key isn't": answer(hpke_pq_public_key="34" * 32),
            "tls_public_key_fp isn't": answer(tls_public_key_fp="EF" * 32),
            "freshness has run out": answer(freshness_expires_at="2020-01-01T00:00:00Z"),
            "times aren't times": answer(freshness_expires_at="soon"),
            "no measured platform": answer(platform="sgx"),
        }
        for words, out in refusals.items():
            with self.subTest(words=words), self.assertRaisesRegex(Rejected, words):
                read(out)
        # A recorded document's deadline is judged as of when it was received.
        old = answer(freshness_expires_at="2026-12-26T20:19:30Z")
        self.assertEqual(read(old, at=RECEIVED).freshness_expires_at.day, 26)
        with self.assertRaisesRegex(NotInstalled, "tinfoil 0.15.0"):
            read(answer().replace(b'"0.16.1"', b'"0.15.0"'))
        with self.assertRaisesRegex(RunnerFailed, "too long"):
            read(b" " * (tinfoil_v3.MAX_ANSWER_BYTES + 1))

    def test_the_fetch_rules_hold_whatever_the_client(self):
        nonce = tinfoil_v3.new_nonce()
        self.assertEqual(len(nonce), 32)
        self.assertNotEqual(nonce, tinfoil_v3.new_nonce())
        self.assertEqual(tinfoil_v3.document_url("https://inference.tinfoil.sh/", nonce),
                         f"https://inference.tinfoil.sh/.well-known/tinfoil-attestation"
                         f"?nonce={nonce.hex()}")
        with self.assertRaises(ValueError):
            tinfoil_v3.document_url("https://inference.tinfoil.sh", b"short")
        self.assertEqual(tinfoil_v3.FETCH_HEADERS["Accept-Encoding"], "gzip, deflate")
        self.assertEqual(tinfoil_v3.read_capped([b"ab", b"cd"], limit=4), b"abcd")
        with self.assertRaisesRegex(tinfoil_v3.V3Error, "larger than"):
            tinfoil_v3.read_capped([b"ab", b"cde"], limit=4)
        with self.assertRaisesRegex(tinfoil_v3.V3Error, "in time"):
            tinfoil_v3.read_capped([b"ab"], deadline=time.monotonic() - 1)

    def test_a_document_whose_stream_ends_after_the_deadline_is_refused(self):
        """Every chunk came in time, but the end of the stream didn't: the deadline holds
        for the whole read, not only as each chunk arrives. From SealedLore's 24bf092."""
        def ends_late():
            yield b'{"format": '
            yield b'"v3"}'
            time.sleep(0.6)  # the server holding the end of the stream back

        with self.assertRaisesRegex(tinfoil_v3.V3Error, "in time"):
            tinfoil_v3.read_capped(ends_late(), deadline=time.monotonic() + 0.2)

    def test_a_read_that_fails_at_the_deadline_is_said_as_the_deadline(self):
        """The caller's client keeps each read to the time left: the read the server
        leaves hanging times out at the deadline, and that is the deadline, not a
        connection gone wrong."""
        def hangs():
            yield b'{"format": '
            time.sleep(0.4)  # the read, given the time left, runs out with it
            raise TimeoutError("timed out")

        with self.assertRaisesRegex(tinfoil_v3.V3Error, "in time"):
            tinfoil_v3.read_capped(hangs(), deadline=time.monotonic() + 0.3)


# ---- the key to seal to ---------------------------------------------------------------

def keys():
    """A real X25519 key and a real ML-KEM-768 + X25519 (X-Wing) key."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    from ehbp.xwing import XWingPrivateKey

    x25519 = X25519PrivateKey.generate().public_key().public_bytes(Encoding.Raw,
                                                                    PublicFormat.Raw)
    return x25519.hex(), XWingPrivateKey(os.urandom(32)).to_public_bytes().hex()


def facts_with(hpke, pq=""):
    return replace(read(answer()), hpke_public_key=hpke, hpke_pq_public_key=pq)


def sealing_available():
    try:
        keys()
    except Exception:  # no ehbp 0.8.0, or a cryptography without ML-KEM
        return False
    return True


@unittest.skipUnless(sealing_available(), "Privacy Mode's client (tinfoil-ehbp 0.8.0, a "
                                          "cryptography with ML-KEM) is not installed here")
class TheKeyToSealTo(unittest.TestCase):
    def test_the_post_quantum_key_is_sealed_to_where_the_document_offers_it(self):
        x25519, xwing = keys()
        self.assertEqual(tinfoil_v3.sealing_key(facts_with(x25519, xwing)),
                         (xwing, MLKEM768_X25519))
        self.assertEqual(tinfoil_v3.sealing_key(facts_with(x25519)), (x25519, X25519))

    def test_a_post_quantum_key_that_fails_its_check_is_refused_not_passed_over(self):
        """FIPS 203's check of the encapsulation key: coefficients past q."""
        x25519, xwing = keys()
        broken = "ff" * 1184 + xwing[2 * 1184:]
        with self.assertRaisesRegex(Rejected, "mlkem768-x25519 key doesn't load"):
            tinfoil_v3.sealing_key(facts_with(x25519, broken))

    def test_without_ml_kem_here_the_x25519_key_is_used_as_the_sdk_does(self):
        from unittest import mock

        from cryptography.exceptions import UnsupportedAlgorithm
        from ehbp import InvalidKeyConfigError, ServerIdentity

        x25519, xwing = keys()
        real = ServerIdentity.from_public_key_hex.__func__

        def no_ml_kem(cls, key):
            if len(key) == 2 * 1216:
                try:
                    raise UnsupportedAlgorithm("ML-KEM isn't in this OpenSSL")
                except UnsupportedAlgorithm as exc:
                    raise InvalidKeyConfigError(f"invalid public key: {exc}") from exc
            return real(cls, key)

        with mock.patch.object(ServerIdentity, "from_public_key_hex",
                               classmethod(no_ml_kem)):
            self.assertEqual(tinfoil_v3.sealing_key(facts_with(x25519, xwing)),
                             (x25519, X25519))


# ---- the real verifier, on a recorded document ----------------------------------------

def installed():
    from mediabrowser.core.tinfoil_direct import verifier_folder
    folder = verifier_folder()
    return None if tinfoil_v3.folder_problem(folder) else folder


@unittest.skipIf(installed() is None, "tinfoil 0.16.1 is not installed here "
                                      "(tools/install-private-mode.sh)")
class TheRealVerifier(unittest.TestCase):
    def verify(self, document=DOCUMENT, nonce=NONCE, **kwargs):
        kwargs.setdefault("at", RECEIVED)
        return tinfoil_v3.verify(document, nonce, installed(),
                                 paths=sealed.client_folders(), **kwargs)

    def test_the_recorded_document_verifies_as_of_when_it_was_received(self):
        facts = self.verify()
        self.assertEqual((facts.code_tag, facts.code_digest), ("v0.0.193", RECORDED_DIGEST))
        self.assertEqual(facts.config_repo, tinfoil_v3.ROUTER_REPO)
        self.assertEqual(facts.tls_public_key_fp, RECORDED_TLS)
        self.assertEqual((facts.platform, facts.measurement),
                         ("sev-snp", {"launch": RECORDED_LAUNCH}))
        self.assertEqual(facts.hpke_public_key_format, tinfoil_v3.X25519_FORMAT)
        self.assertEqual(len(facts.hpke_pq_public_key), 2 * 1216)
        self.assertEqual(facts.freshness_expires_at,
                         dt.datetime(2026, 12, 26, 20, 19, 30, tzinfo=dt.UTC))
        if sealing_available():
            self.assertEqual(tinfoil_v3.sealing_key(facts),
                             (facts.hpke_pq_public_key, MLKEM768_X25519))

    def test_the_recorded_document_is_refused_for_anything_else(self):
        import base64
        with self.assertRaisesRegex(Rejected, "envelope"):
            self.verify(nonce=bytes(32))
        with self.assertRaisesRegex(Rejected, "provenance"):
            self.verify(repo="tinfoilsh/other")
        # Another TLS key put in its crypto material: not the one the quote binds.
        document = json.loads(DOCUMENT)
        material = base64.b64decode(document["crypto_material"]).replace(
            RECORDED_TLS.encode(), b"0" * 64)
        self.assertIn(b"0" * 64, material)
        document["crypto_material"] = base64.b64encode(material).decode()
        with self.assertRaises(Rejected):
            self.verify(document=json.dumps(document).encode())
        # Once its own deadline has passed, it holds no more.
        with self.assertRaises(Rejected):
            self.verify(at=RECEIVED + dt.timedelta(days=6))

    def test_the_installed_sdk_asks_for_what_the_record_says(self):
        import importlib.metadata
        (dist,) = importlib.metadata.distributions(path=[str(installed())])
        self.assertEqual(dist.version, tinfoil_v3.TINFOIL_VERSION)
        self.assertEqual(sorted(dist.requires or []), sorted(REQUIRES_DIST))


# ---- what it rests on -----------------------------------------------------------------

def locked(path):
    text = (PACKAGING / path).read_text(encoding="utf-8")
    return {re.sub(r"[-_.]+", "-", name).lower(): version for name, version in
            re.findall(r"^([A-Za-z0-9_.-]+)==(\S+) \\$", text, re.M)}


def version(text):
    return tuple(int(part) for part in text.split("."))


class WhatItRestsOn(unittest.TestCase):
    def test_privacy_modes_lock_meets_what_tinfoil_0_16_1_asks_for(self):
        """The verifier's process runs on Privacy Mode's own packages (with the app's
        cryptography, the same version in both locks): every one tinfoil 0.16.1 asks for,
        as its wheel's metadata says, is locked at a version it accepts."""
        private = locked("private-mode.lock")
        for text in REQUIRES_DIST:
            if "extra ==" in text:
                continue
            name, floor = re.fullmatch(r"([A-Za-z0-9_.-]+)>=([0-9.]+)", text).groups()
            with self.subTest(name=name):
                self.assertIn(name, private)
                self.assertGreaterEqual(version(private[name]), version(floor))

    def test_tinfoil_0_16_1_is_locked_alone_by_hash(self):
        self.assertEqual(locked("tinfoil-v3.lock"), {"tinfoil": tinfoil_v3.TINFOIL_VERSION})
        lock = (PACKAGING / "tinfoil-v3.lock").read_text(encoding="utf-8")
        self.assertIn(f"sha256:{WHEEL_SHA256}", lock)
        wanted = (PACKAGING / "tinfoil-v3.in").read_text(encoding="utf-8")
        self.assertRegex(wanted, rf"(?m)^tinfoil=={re.escape(tinfoil_v3.TINFOIL_VERSION)}$")
        script = (PACKAGING / "lock-private-mode.sh").read_text(encoding="utf-8")
        self.assertIn("compile --quiet tinfoil-v3.in -o tinfoil-v3.lock --no-deps", script)
        # Privacy Mode's own stays the relay's.
        self.assertEqual(locked("private-mode.lock")["tinfoil"], "0.15.0")

    def test_the_app_names_the_suites_as_the_runner_does_and_starts_without_it(self):
        """private_ai.py keeps the suites' names and words itself, the runner's own (as DA
        Assistant's privacy.py, whose part it shares line for line): nothing the app
        imports at start imports the runner, which only Tinfoil's own API needs."""
        from mediabrowser.core import private_ai as privacy
        self.assertEqual((privacy.X25519, privacy.MLKEM768_X25519),
                         (tinfoil_v3.X25519, tinfoil_v3.MLKEM768_X25519))
        self.assertEqual(privacy.SUITE_WORDS, tinfoil_v3.SUITE_WORDS)
        for name in ("core/private_ai.py", "core/sealed.py", "core/ai.py", "gui/app.py"):
            tree = ast.parse((ROOT / "mediabrowser" / name).read_text(encoding="utf-8"))
            for node in tree.body:
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    named = {getattr(node, "module", None) or ""} | {
                        alias.name for alias in node.names}
                    self.assertFalse({"tinfoil_v3", "tinfoil_direct"} & named, name)

    def test_the_module_needs_nothing_of_any_app_to_run_as_the_child(self):
        """Run by path in a process of its own, and copied line for line from SealedLore:
        at its top, the standard library alone."""
        tree = ast.parse(Path(tinfoil_v3.__file__).read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = ([node.module] if isinstance(node, ast.ImportFrom)
                         else [n.name for n in node.names])
                for name in names:
                    top = (name or "").split(".")[0]
                    self.assertTrue(top == "__future__" or top in sys.stdlib_module_names,
                                    name)

    def test_the_source_install_puts_it_in_place_only_once_it_verifies(self):
        """tools/install-private-mode.sh: tinfoil 0.16.1 alone, by hash, into a folder
        beside; the recorded document verified with it, on the packages it installed;
        then in place of the old one, and not before."""
        script = (ROOT / "tools" / "install-private-mode.sh").read_text(encoding="utf-8")
        start = script.index('v3_staging="$(mktemp -d "$DATA/.tinfoil-v3.new.XXXXXX")"')
        part = script[start:]
        install = part[part.index("pip install"):part.index('-r "$V3_LOCK"')]
        for flag in ("--isolated", "--require-hashes", "--only-binary :all:", "--no-deps",
                     '--target "$v3_staging"'):
            self.assertIn(flag, install)
        self.assertIn('V3_LOCK="$ROOT/packaging/tinfoil-v3.lock"', script)
        verified = part.index("tinfoil_v3.verify(")
        self.assertIn("paths=[packages]", part)
        self.assertIn("at=dt.datetime.fromisoformat", part)
        self.assertIn("tinfoil_v3.sealing_key(facts)", part)
        self.assertLess(verified, part.index('swap "$v3_staging" "$V3_DEST"'))
        self.assertIn('rm -rf -- "$DEST" "$V3_DEST"', script)   # --remove takes both

