# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""The AppImage's packaging: the X libraries it carries (packaging/appimage/build.sh's
DEBIAN_LIBS) cover what Qt's xcb plugins need beyond what a desktop with no X11 session
has (packaging/appimage/check-x11-libs.sh, which build.sh runs). 0.23.0's first build
carried xkbcommon-x11 but not the libxcb-xkb it and the xcb plugin link, and a stock
Ubuntu 26.04 GNOME, which has no libxcb-xkb1, opened no window at all (lab, Nov 12
2026). Checked here against the PySide6 this suite runs, the version the AppImage
carries; the carried libraries stand in as empty files named as build.sh names them."""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "packaging" / "appimage" / "build.sh"
CHECK = ROOT / "packaging" / "appimage" / "check-x11-libs.sh"

needs_objdump = pytest.mark.skipif(shutil.which("objdump") is None,
                                   reason="needs objdump (binutils)")


def carried():
    """The sonames of the Debian packages build.sh carries in usr/lib/x11:
    libxcb-xkb1 gives libxcb-xkb.so.1, libxkbcommon-x11-0 libxkbcommon-x11.so.0."""
    text = BUILD.read_text()
    block = text[text.index("DEBIAN_LIBS=("):]
    block = block[:block.index("\n)")]
    names = []
    for line in block.splitlines():
        found = re.match(r'\s*"\S*?/(lib[^/_]+)_\S+\.deb\s+[0-9a-f]{64}"', line)
        if found:
            stem, number = re.fullmatch(r"(lib.+?)-?(\d+)", found.group(1)).groups()
            names.append(f"{stem}.so.{number}")
    return names


def appdir(root: Path, libraries) -> Path:
    """An AppDir as build.sh lays one out: PySide6's Qt in the Python's site-packages
    (this suite's own, linked), and the X libraries it carries."""
    import PySide6
    site = root / "opt" / "python3.12" / "lib" / "python3.12" / "site-packages" / "PySide6"
    site.mkdir(parents=True)
    (site / "Qt").symlink_to(Path(PySide6.__file__).parent / "Qt")
    x11 = root / "usr" / "lib" / "x11"
    x11.mkdir(parents=True)
    for name in libraries:
        (x11 / name).write_bytes(b"")
    return root


def check(root: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(CHECK), str(root)], capture_output=True, text=True,
                          timeout=120)


def test_build_sh_names_each_package_it_carries():
    assert carried() == [
        "libxcb-cursor.so.0", "libxcb-icccm.so.4", "libxcb-image.so.0",
        "libxcb-keysyms.so.1", "libxcb-render-util.so.0", "libxcb-util.so.1",
        "libxkbcommon.so.0", "libxkbcommon-x11.so.0", "libxcb-xkb.so.1"]


@needs_objdump
def test_what_it_carries_covers_what_qts_xcb_plugins_need(tmp_path):
    done = check(appdir(tmp_path, carried()))
    assert done.returncode == 0, done.stderr
    assert "every X library Qt's xcb plugins need is carried" in done.stdout


@needs_objdump
def test_the_build_stops_on_one_it_does_not_carry(tmp_path):
    done = check(appdir(tmp_path, [name for name in carried()
                                   if name != "libxcb-xkb.so.1"]))
    assert done.returncode == 1
    assert "Qt's xcb plugins need libxcb-xkb.so.1, which the AppImage doesn't carry" \
        in done.stderr


def test_a_source_install_takes_no_cryptography_older_than_the_appimage_ships():
    """The TEE checks verify Intel's and NVIDIA's signatures with cryptography (and
    tinfoil, sigstore and keyring's SecretStorage use it): wherever dependencies are
    declared for a source install, it is floored at what both locks ship, 50.0.2, as the
    author's other apps floor it (Nov 14 2026)."""
    import tomllib

    floor = "cryptography>=50.0.2"
    dependencies = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
        "dependencies"]
    assert floor in dependencies
    private_in = (ROOT / "packaging" / "private-mode.in").read_text().splitlines()
    assert floor in private_in
    for lock in ("packaging/private-mode.lock", "packaging/appimage/requirements.txt"):
        pinned = re.search(r"^cryptography==([\d.]+)", (ROOT / lock).read_text(), re.M)
        assert pinned, lock
        assert tuple(int(n) for n in pinned.group(1).split(".")) >= (50, 0, 2), lock


# --- what the locks pin ----------------------------------------------------------------


def _version(text: str) -> tuple[int, ...]:
    return tuple(int(n) for n in text.split("."))


def _pins(lock: str) -> dict[str, str]:
    """What a lock pins, by the package's name as pip compares them."""
    text = (ROOT / lock).read_text(encoding="utf-8")
    return {re.sub(r"[-_.]+", "-", name).lower(): version
            for name, version in re.findall(r"^([A-Za-z0-9_.-]+)==(\S+) ", text, re.M)}


# The Private Mode client's packages an advisory floors (packaging/private-mode.in): the
# first version with the fix, and the advisory.
PRIVATE_MODE_ADVISORIES = {
    "pyasn1": ("0.6.5", "GHSA-2qm8-x737-gmw5"),
    "dnspython": ("2.9.2", "GHSA-vvf4-9x63-8xvv"),
    "urllib3": ("2.8.1", "GHSA-rhw4-jf8v-p749"),
    "httpx2": ("2.18.0", "GHSA-9333-m6rv-gmq9"),
    "httpcore2": ("2.18.0", "GHSA-9333-m6rv-gmq9, with the httpx2 that pins it"),
    "pydantic": ("2.14.2", "GHSA-3r8g-cqwr-jr29"),
    "platformdirs": ("4.14.8", "GHSA-pcvr-9h68-jv86"),
}


def test_the_private_mode_lock_meets_every_floor_it_is_locked_from():
    """uv keeps what the lock already pins, so a floor raised in private-mode.in is only
    there once the lock is made again: a floor the lock is under means it wasn't."""
    floors = re.findall(r"^([A-Za-z0-9_.-]+)>=([\d.]+)$",
                        (ROOT / "packaging" / "private-mode.in").read_text(), re.M)
    pins = _pins("packaging/private-mode.lock")
    assert floors
    for name, floor in floors:
        assert _version(pins[name.lower()]) >= _version(floor), name


def test_no_advisory_the_private_mode_client_is_floored_for_is_undone():
    floors = dict(re.findall(r"^([A-Za-z0-9_.-]+)>=([\d.]+)$",
                             (ROOT / "packaging" / "private-mode.in").read_text(), re.M))
    pins = _pins("packaging/private-mode.lock")
    for name, (fixed, advisory) in PRIVATE_MODE_ADVISORIES.items():
        assert _version(floors[name]) >= _version(fixed), advisory
        assert _version(pins[name]) >= _version(fixed), advisory


def test_what_both_locks_pin_they_pin_at_one_version():
    """The AppImage installs both into one Python and carries each package once
    (build.sh stops if they part): a bump in one is a bump in the other."""
    ours = _pins("packaging/appimage/requirements.txt")
    theirs = _pins("packaging/private-mode.lock")
    shared = ours.keys() & theirs.keys()
    assert {"cryptography", "cffi", "pycparser"} <= shared
    assert {name: ours[name] for name in shared} == {name: theirs[name] for name in shared}


def test_the_appimage_carries_a_pyside6_from_before_6_12():
    """6.12.0 drops a reference to None on every call that returns nothing, which aborts
    Python 3.11, and deletes a widget twice at exit (SealedLore's finding, Dec 2026): the
    AppImage stays on 6.11, its Qt and its bindings one release."""
    pins = _pins("packaging/appimage/requirements.txt")
    assert pins["pyside6-essentials"] == pins["shiboken6"]
    assert _version(pins["pyside6-essentials"])[:2] == (6, 11)


def test_a_source_install_takes_no_pyside6_from_6_12_on():
    """For the same reason: CI and a source install take what pyproject.toml allows,
    which was any PySide6 from 6.6 on, so 6.12 the moment it came out."""
    import tomllib

    dependencies = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"][
        "dependencies"]
    assert "PySide6-Essentials>=6.6,<6.12" in dependencies


def test_the_private_mode_lock_keeps_the_sigstore_and_tuf_the_guard_rests_on():
    """sdk_guard reaches into sigstore 4.5's and tuf 7.0's internals, and refuses to attest
    on any other (Unguarded): a relock that moves either refuses every attestation."""
    pins = _pins("packaging/private-mode.lock")
    assert _version(pins["sigstore"])[:2] == (4, 5)
    assert _version(pins["tuf"])[:2] == (7, 0)



def test_the_build_uses_no_setuptools_an_advisory_names():
    """setuptools builds the app's own package for the AppImage (build-requirements.txt):
    84.1.0 fixes GHSA-xmj3-9gf7-h52w and GHSA-grgh-hr87-3jpw."""
    pins = _pins("packaging/appimage/build-requirements.txt")
    assert _version(pins["setuptools"]) >= (84, 1, 0)

def test_the_builds_smoke_test_reads_no_keyring():
    """The smoke test opens the window, which reads the keys from the keyring: on a build
    host whose keyring is locked and has no one to unlock it, that waited for ever. It runs
    with the null backend, as it runs with a data folder of its own."""
    text = BUILD.read_text(encoding="utf-8")
    smoke = text[text.index('log "Smoke test"'):text.index('rm -rf "$SMOKE_HOME"\n\nlog')]
    assert "PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring" in smoke


# --- the Python base, after python-appimage has moved on -----------------------------


def _fetch_any(tmp_path, *urls):
    """build.sh's fetch_any, run with a curl that has no answer from python-appimage
    (its rolling release moved on) and the base from anywhere else: what it fetched."""
    import hashlib
    import os

    text = BUILD.read_text(encoding="utf-8")
    start = text.index("fetch_any() {")
    function = text[start:text.index("\n}\n", start) + 3]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl = bin_dir / "curl"
    curl.write_text(
        "#!/usr/bin/env bash\n"
        'out=""; while [ $# -gt 1 ]; do [ "$1" = -o ] && out="$2"; shift; done\n'
        'case "$1" in *niess*) exit 22;; *wrong*) printf other > "$out";; '
        '*) printf base > "$out";; esac\n', encoding="utf-8")
    curl.chmod(0o755)
    target = tmp_path / "python.AppImage"
    sum_ = hashlib.sha256(b"base").hexdigest()
    done = subprocess.run(
        ["bash", "-c", function + f'fetch_any "{target}" {sum_} ' + " ".join(urls)],
        env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}"},
        capture_output=True, text=True, timeout=30)
    return done, target


def test_the_python_base_has_a_second_address_on_this_projects_release():
    """A fixed release that carries it, not each release: a second AppImage in a release
    left AppImage managers (Shelly) unable to tell which was the app."""
    text = BUILD.read_text(encoding="utf-8")
    assert ('PYTHON_FALLBACK_URL="https://github.com/DigitalArchon/DAMediaBrowser/releases/'
            'download/v1.0.0rc1/$PYTHON_APPIMAGE"') in text
    assert "attach the Python base" not in text
    assert ('fetch_any "$CACHE/$PYTHON_APPIMAGE" "$PYTHON_SHA256" "$PYTHON_URL" '
            '"$PYTHON_FALLBACK_URL"') in text


def test_the_base_comes_from_the_second_address_when_the_first_is_gone(tmp_path):
    done, target = _fetch_any(tmp_path, "https://github.com/niess/python-appimage/base",
                              "https://github.com/DigitalArchon/DAMediaBrowser/base")
    assert done.returncode == 0, done.stderr
    assert target.read_bytes() == b"base"


def test_a_base_with_another_sum_is_never_taken(tmp_path):
    done, target = _fetch_any(tmp_path, "https://github.com/niess/python-appimage/base",
                              "https://example.org/wrong")
    assert done.returncode != 0 and not target.exists()
    assert "pinned sum" in done.stderr


# --- Tinfoil's V3 verifier in the AppImage -------------------------------------------


def test_the_appimage_carries_the_v3_verifier_alone_by_hash():
    """tinfoil 0.16.1 alone, by hash from packaging/tinfoil-v3.lock, in a folder of its
    own beside Privacy Mode's client; the build stops unless the folder holds that and
    nothing else, and the image meets what it asks for. As DA Assistant's (c6aa43b)."""
    text = BUILD.read_text(encoding="utf-8")
    assert 'TINFOIL_V3_LOCK="$REPO/packaging/tinfoil-v3.lock"' in text
    assert 'TINFOIL_V3="$APPDIR/opt/python3.12/tinfoil-v3"' in text
    joined = re.sub(r"\s*\\\n\s*", " ", text)
    assert ('"${PIP[@]}" --require-hashes --only-binary=:all: --no-deps '
            '--target "$TINFOIL_V3" -r "$TINFOIL_V3_LOCK"') in joined
    assert "not tinfoil 0.16.1 alone" in text
    assert "tinfoil 0.16.1 needs {text}; the image has" in text


def test_the_build_verifies_the_recorded_document_as_the_app_would():
    text = BUILD.read_text(encoding="utf-8")
    start = text.index("<<'V3_RUNS'")
    check = text[start:text.index("\nV3_RUNS\n", start)]
    for words in ("tinfoil_v3.verify(", "paths=sealed.client_folders()",
                  'at=dt.datetime.fromisoformat(record["received_at"])',
                  "tinfoil_v3.sealing_key(facts)", "suite != tinfoil_v3.MLKEM768_X25519",
                  'md.version("tinfoil") != "0.15.0"'):
        assert words in check
    # Before the image's bytecode is made, which removes what the check compiled; and
    # the folder compiled with the rest.
    assert start < text.index('find "$APPDIR" -name "__pycache__" -type d -prune')
    assert '-s "$APPDIR" -p / "$TINFOIL_V3"' in text


def test_apprun_names_the_verifier_and_hands_children_back_what_they_had():
    from mediabrowser.core import tinfoil_direct

    apprun = (ROOT / "packaging" / "appimage" / "AppRun").read_text(encoding="utf-8")
    assert (f'export {tinfoil_direct.FOLDER_VARIABLE}='
            f'"$HERE/opt/python3.12/tinfoil-v3"') in apprun
    keys = re.search(r'export APPIMAGE_HOST_ENV_KEYS="([^"]*)"', apprun)[1].split()
    assert tinfoil_direct.FOLDER_VARIABLE in keys
