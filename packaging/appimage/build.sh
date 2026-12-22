#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
# Build DA Media Browser as a single-file AppImage:
#   dist/DAMediaBrowser-<version>-x86_64.AppImage
#
# Runs on any x86_64 Linux with bash, curl and sha256sum. Downloads
# (HTTPS only, each checked where a checksum can be pinned) are cached in
# build/appimage/cache, so a rebuild after a code change is quick.
#
# What goes in:
#   - a relocatable CPython 3.12 built for glibc 2.28 (python-appimage). The
#     floor that matters is PySide6's: 6.10 and later are built for glibc
#     2.34, so the result runs on Ubuntu 22.04 / Debian 12 / Fedora 35 /
#     RHEL 9 and newer;
#   - the app and PySide6-Essentials, pinned to the version this repo is
#     tested with. Essentials rather than the full PySide6: the add-ons are
#     hundreds of megabytes this app never imports;
#   - Privacy Mode's end-to-end encryption client, Tinfoil's SDK, from
#     packaging/private-mode.lock, beside the Python it runs on;
#   - Tinfoil's V3 verifier, tinfoil 0.16.1 alone, from
#     packaging/tinfoil-v3.lock, in a folder of its own beside that;
#   - the X11 helper libraries Qt's xcb plugin needs and many systems lack,
#     taken from Debian 11 (built for glibc <= 2.17) rather than from
#     whatever machine runs this script - a host's copy can need a newer
#     glibc than the systems the AppImage is for (Ubuntu 24.04's
#     libxcb-cursor needs 2.38).
#
# What does NOT go in: ffmpeg, ffprobe, mpv and libbluray. See AppRun.
#
# The build is reproducible: the same commit gives the same AppImage, byte
# for byte, whoever builds it and wherever the checkout is. Everything that
# goes in is pinned by checksum (the Python base, every wheel, the Debian
# libraries, appimagetool and the AppImage runtime); every file's time is the
# last commit's (SOURCE_DATE_EPOCH) and its owner root; nothing inside names
# the folder it was built in. verify-reproducible.sh builds a commit twice,
# in two different places, and compares.
set -euo pipefail
umask 022

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
BUILD="$REPO/build/appimage"
# Downloads only: sharing one between checkouts changes nothing in the result.
CACHE="${MCB_BUILD_CACHE:-$BUILD/cache}"
APPDIR="$BUILD/DAMediaBrowser.AppDir"
DIST="$REPO/dist"

VERSION="$(sed -n 's/^version = "\(.*\)"/\1/p' "$REPO/pyproject.toml" | head -1)"
OUTPUT="$DIST/DAMediaBrowser-$VERSION-x86_64.AppImage"

PYTHON_APPIMAGE="python3.12.15-cp312-cp312-manylinux_2_28_x86_64.AppImage"
PYTHON_URL="https://github.com/niess/python-appimage/releases/download/python3.12/$PYTHON_APPIMAGE"
PYTHON_SHA256="929ce69b45955bfc74af81fd65a65c3ad240593c99b3574466a94ebf0f987ebf"
# python-appimage's "python3.12" release is rolling: when CPython's next patch
# release comes out its files are replaced, and this one's address answers 404
# (3.12.14's went so). So this project keeps the file on a release of its own,
# and a build fetches it from there once python-appimage has moved on - checked
# against the same sha256, so it can only be the very file. 3.12.15 is on
# v1.0.0rc1 (and v1.0.0rc2), which no longer change. It isn't attached to every
# release: with two AppImages in a release, AppImage managers (Shelly) can't
# tell which is the app, and report no update. A new base goes once onto a
# pre-release of its own, never an app release, and this address moves to it.
PYTHON_FALLBACK_URL="https://github.com/DigitalArchon/DAMediaBrowser/releases/download/v1.0.0rc1/$PYTHON_APPIMAGE"
# A tagged release of each, never "continuous": that moves under a build.
# appimagetool carries its own mksquashfs, so the host's doesn't matter.
APPIMAGETOOL="appimagetool-1.9.1-x86_64.AppImage"
APPIMAGETOOL_URL="https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage"
APPIMAGETOOL_SHA256="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
RUNTIME="runtime-20251108-x86_64"
RUNTIME_URL="https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64"
RUNTIME_SHA256="2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"

# PySide6 and what builds the app's package, each by version and hash.
REQUIREMENTS="$HERE/requirements.txt"
BUILD_REQUIREMENTS="$HERE/build-requirements.txt"
# Tinfoil's SDK and all it needs, each by version and hash.
PRIVATE_MODE_LOCK="$REPO/packaging/private-mode.lock"
# Tinfoil's V3 verifier, tinfoil 0.16.1 alone, by version and hash.
TINFOIL_V3_LOCK="$REPO/packaging/tinfoil-v3.lock"

DEBIAN_POOL="https://deb.debian.org/debian/pool/main"
DEBIAN_LIBS=(
    # path in the pool                                              sha256
    "x/xcb-util-cursor/libxcb-cursor0_0.1.1-4_amd64.deb             bab731cd0143303f77461dd0a03ad20807bd3d767d5d6af6a11ff99c3b7aeac3"
    "x/xcb-util-wm/libxcb-icccm4_0.4.1-1.1_amd64.deb                f323194cb04cd4e5ae064fafec39db6dcf8a431cbd65a0bc53fa6c359862d8ff"
    "x/xcb-util-image/libxcb-image0_0.4.0-1+b3_amd64.deb            36a381bb18c9f349a53457c66b3d1825631f3e50c4f6c12326cf05257302172d"
    "x/xcb-util-keysyms/libxcb-keysyms1_0.4.0-1+b2_amd64.deb        aed1436db9a3e63b10d00c4ed16248b5c82b5dd2963a83a761f406af65eb4b49"
    "x/xcb-util-renderutil/libxcb-render-util0_0.3.9-1+b1_amd64.deb be4b38a63e65c84e2f1322f044d05a9baa677e0f3dc68b742a0a109a3ff40ae9"
    "x/xcb-util/libxcb-util1_0.4.0-1+b1_amd64.deb                   4c48af51fb2ac1be0490067e7450aeda27bf6c6c395165de02199eee4835336f"
    # Qt calls only xkbcommon's 0.5-era API, all present in 1.0.3; bundling the
    # pair keeps xkbcommon-x11 matched to the xkbcommon it was built with.
    "libx/libxkbcommon/libxkbcommon0_1.0.3-2_amd64.deb              d74d0b9f0a6641b44c279644c7ac627fa7a9b92350b7c6ff37da94352885bcfc"
    "libx/libxkbcommon/libxkbcommon-x11-0_1.0.3-2_amd64.deb         c786f80d1a5405e96167ebbebdd7d100b356c0a3ae0f87fb6f65f05f2e723f72"
    # What Qt's xcb plugin and xkbcommon-x11 need of the X server's keyboard
    # extension. A full X11 desktop has it; one with no X11 session doesn't: a
    # stock Ubuntu 26.04 GNOME, where 0.23.0's first build stopped before any
    # window (lab, Nov 12 2026), as SealedLore's AppImage did (3.1.0b4). The
    # sha256 is Debian's Packages index's for bullseye. check-x11-libs.sh fails
    # the build if another such library goes missing.
    "libx/libxcb/libxcb-xkb1_1.14-3_amd64.deb                       91d9359576312d2d868114b49d4fddeb264542fe98d5dbb7bd0b7f61cec86562"
)

# The oldest glibc the AppImage runs on; anything inside needing more fails the build.
GLIBC_FLOOR="2.34"

log() { printf '\n==> %s\n' "$*"; }

# Every time inside is the last commit's; outside a git checkout (a source
# tarball) it must be given.
if [ -z "${SOURCE_DATE_EPOCH:-}" ]; then
    SOURCE_DATE_EPOCH="$(git -C "$REPO" log -1 --format=%ct 2>/dev/null)" || {
        echo "not a git checkout: set SOURCE_DATE_EPOCH" >&2
        exit 1
    }
fi
export SOURCE_DATE_EPOCH
# Python's own sources of variation: set iteration order (which reaches
# marshalled code), and .pyc files written by whatever the build imports.
export PYTHONHASHSEED=0 PYTHONDONTWRITEBYTECODE=1
# mksquashfs reads SOURCE_DATE_EPOCH itself, for the image's time and every
# file's. C.UTF-8 sorts as C does, and Qt wants UTF-8.
export TZ=UTC LC_ALL=C.UTF-8

fetch() {  # fetch <url> <file> [sha256]
    local url="$1" file="$2" sum="${3:-}"
    if [ ! -f "$file" ]; then
        curl --proto '=https' --tlsv1.2 -fL --retry 3 -o "$file.part" "$url"
        mv "$file.part" "$file"
    fi
    if [ -n "$sum" ] && ! echo "$sum  $file" | sha256sum -c --quiet -; then
        echo "checksum mismatch for $file (from $url)" >&2
        echo "the upstream file changed; check it and update the pinned sum" >&2
        rm -f "$file"
        exit 1
    fi
}

fetch_any() {  # fetch_any <file> <sha256> <url>...: from the first address that has it
    local file="$1" sum="$2" url
    shift 2
    if [ -f "$file" ] && echo "$sum  $file" | sha256sum -c --quiet - 2>/dev/null; then
        return 0
    fi
    rm -f "$file"
    for url in "$@"; do
        if curl --proto '=https' --tlsv1.2 -fL --retry 3 -o "$file.part" "$url"; then
            mv "$file.part" "$file"
            if echo "$sum  $file" | sha256sum -c --quiet - 2>/dev/null; then
                return 0
            fi
            echo "the file from $url isn't the one pinned; trying the next address" >&2
            rm -f "$file"
        else
            rm -f "$file.part"
            echo "$url couldn't be fetched; trying the next address" >&2
        fi
    done
    echo "no address gave $(basename "$file") with its pinned sum $sum" >&2
    exit 1
}

mkdir -p "$BUILD" "$CACHE" "$DIST"
rm -rf "$APPDIR"

log "Python base"
fetch_any "$CACHE/$PYTHON_APPIMAGE" "$PYTHON_SHA256" "$PYTHON_URL" "$PYTHON_FALLBACK_URL"
chmod +x "$CACHE/$PYTHON_APPIMAGE"
# --appimage-extract needs no FUSE, so this works in containers too.
(cd "$BUILD" && rm -rf squashfs-root && "$CACHE/$PYTHON_APPIMAGE" --appimage-extract >/dev/null)
mv "$BUILD/squashfs-root" "$APPDIR"
# Its own launcher, desktop entry and icon give way to this app's.
rm -f "$APPDIR"/AppRun "$APPDIR"/*.desktop "$APPDIR"/*.png "$APPDIR"/.DirIcon
rm -rf "$APPDIR/usr/share/applications" "$APPDIR/usr/share/metainfo" "$APPDIR/usr/share/icons"
PYTHON="$APPDIR/opt/python3.12/bin/python3.12"

log "The app, PySide6 and keyring"
export PYTHONNOUSERSITE=1 PIP_DISABLE_PIP_VERSION_CHECK=1
unset PYTHONHOME PYTHONPATH
# --no-compile: pip's .pyc files would record where they were built.
PIP=("$PYTHON" -s -m pip install --quiet --no-warn-script-location --no-compile
     --cache-dir "$CACHE/pip")
"${PIP[@]}" --require-hashes --only-binary=:all: --no-deps -r "$REQUIREMENTS"
"${PIP[@]}" --require-hashes --only-binary=:all: --no-deps -r "$BUILD_REQUIREMENTS"
# setuptools builds in the repo's own build/lib and *.egg-info and never
# clears them, so a module deleted from the source would otherwise ride
# along into every AppImage after it. They are only ever scratch.
rm -rf "$REPO/build/lib" "$REPO"/build/bdist.* "$REPO"/*.egg-info
# With the pinned setuptools above, not whatever an isolated build fetches.
"${PIP[@]}" --no-deps --no-build-isolation "$REPO"
rm -rf "$REPO/build/lib" "$REPO"/build/bdist.* "$REPO"/*.egg-info
# secretstorage by name: keyring swallows its ImportError and would
# quietly find no keyring at all.
"$PYTHON" -s -c "import mediabrowser.gui.app, PySide6.QtWidgets, keyring, secretstorage"
# The installed package must be exactly the source's modules, no more.
INSTALLED="$("$PYTHON" -s -c 'import mediabrowser, os; print(os.path.dirname(mediabrowser.__file__))')"
if ! diff <(cd "$REPO/mediabrowser" && find . -name '*.py' | sort) \
          <(cd "$INSTALLED" && find . -name '*.py' | sort) >/dev/null; then
    echo "the installed package doesn't match the source's modules:" >&2
    diff <(cd "$REPO/mediabrowser" && find . -name '*.py' | sort) \
         <(cd "$INSTALLED" && find . -name '*.py' | sort) >&2 || true
    exit 1
fi

log "Privacy Mode's end-to-end encryption client"
SITE="$("$PYTHON" -s -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
# Into a folder of its own beside the Python (mediabrowser/core/vendored.py
# finds it there), as wheels only, each checked against the lock. The lock
# names every platform's wheel for some packages, so the platforms are given
# rather than read from this machine: two machines with different glibcs
# must pick the same files. pip takes a manylinux_2_28 platform as that one
# alone, so every one the bundled Python runs is named, best first.
PRIVATE_MODE="$APPDIR/opt/python3.12/private-mode"
PLATFORMS=()
for minor in $(seq 28 -1 17); do
    PLATFORMS+=(--platform "manylinux_2_${minor}_x86_64")
done
PLATFORMS+=(--platform manylinux2014_x86_64 --platform manylinux2010_x86_64
            --platform manylinux1_x86_64)
"${PIP[@]}" --require-hashes --only-binary=:all: --no-deps "${PLATFORMS[@]}" \
    --implementation cp --python-version 3.12 --abi cp312 --abi abi3 --abi none \
    --target "$PRIVATE_MODE" -r "$PRIVATE_MODE_LOCK"
# Its console scripts (sigstore, httpx...) name this build's own Python on
# their first line, and the app runs none of them. Out they go, with their
# lines in each package's RECORD, which hold their hashes: left in, two
# builds in two places differed there.
rm -rf "$PRIVATE_MODE/bin"
sed -i '\|^\(\.\./\)*bin/|d' "$PRIVATE_MODE"/*.dist-info/RECORD
# What both it and site-packages carry is carried once. A package the app
# pins itself (requirements.txt) must be the same version in both locks, or
# one would stand in for the other unseen (DA Assistant once shipped
# cryptography 50.0.1 where its own lock said 50.0.2); lock-private-mode.sh
# locks against requirements.txt, and the build stops if they part. Its copy
# here then goes. What the Python base brought along for its own pip
# (certifi) gives way to the lock's, which is reviewed and newer. Either way
# file by file, as the package's RECORD lists them.
"$PYTHON" -s - "$SITE" "$PRIVATE_MODE" "$REQUIREMENTS" <<'DEDUPE'
import csv, pathlib, re, sys

site, private, requirements = map(pathlib.Path, sys.argv[1:4])


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


pinned = {norm(name) for name in re.findall(r"^([A-Za-z0-9_.-]+)==",
                                             requirements.read_text(), re.M)}


def versions(folder):
    found = {}
    for info in folder.glob("*.dist-info"):
        name, _, version = info.name[:-len(".dist-info")].rpartition("-")
        found[norm(name)] = (version, info)
    return found


def remove(folder, info):
    emptied = set()
    with open(info / "RECORD", newline="") as record:
        rows = list(csv.reader(record))
    for row in rows:
        path = (folder / row[0]).resolve()
        if path.is_relative_to(folder.resolve()) and path.is_file():
            path.unlink()
            emptied.add(path.parent)
    for parent in sorted(emptied, key=lambda p: len(p.parts), reverse=True):
        while parent != folder.resolve() and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent


ours, theirs = versions(site), versions(private)
both = ours.keys() & theirs.keys()
apart = sorted(f"{name} {ours[name][0]} (requirements.txt) vs {theirs[name][0]} "
               f"(private-mode.lock)" for name in both & pinned
               if ours[name][0] != theirs[name][0])
if apart:
    sys.exit("the two locks disagree: " + "; ".join(apart))
for name in sorted(both):
    if name in pinned:
        remove(private, theirs[name][1])
        print(f"  {name} {ours[name][0]}: the app's own copy, not a second")
    else:
        remove(site, ours[name][1])
        print(f"  {name} {theirs[name][0]} from the lock, in place of the Python "
              f"base's {ours[name][0]}")
DEDUPE
# Isolated, as AppRun runs it, so that it is the installed app that is
# checked and not the checkout it may be started from; the folders are given
# as arguments, never written into the code.
"$PYTHON" -I -B - "$PRIVATE_MODE" "$SITE" <<'CLIENT'
import sys

import mediabrowser
from mediabrowser.core import sealed, vendored

ok, message = sealed.available()
assert ok, message
assert vendored.location() == sys.argv[1], vendored.location()
import cryptography  # noqa: E402
import tinfoil  # noqa: E402,F401

assert cryptography.__file__.startswith(sys.argv[2]), cryptography.__file__
print("  " + message + ", with the app's cryptography")
CLIENT

log "Tinfoil's V3 verifier"
# Which Tinfoil's own API is attested with: tinfoil 0.16.1 alone, by hash, in a folder
# of its own beside the client's, where AppRun points the app
# (DA_MEDIA_BROWSER_TINFOIL_V3). It cannot share a process with the tinfoil 0.15.0
# nano-gpt's relay needs (above): its verifier runs in a process of its own on
# private-mode/'s packages (mediabrowser/core/tinfoil_v3.py).
TINFOIL_V3="$APPDIR/opt/python3.12/tinfoil-v3"
"${PIP[@]}" --require-hashes --only-binary=:all: --no-deps \
    --target "$TINFOIL_V3" -r "$TINFOIL_V3_LOCK"
rm -rf "$TINFOIL_V3/bin"
# The build stops unless that folder holds tinfoil 0.16.1 and nothing else, and what it
# asks for is in private-mode/ (or the image's own site-packages) at a version it takes.
"$PYTHON" -I -B - "$TINFOIL_V3" "$PRIVATE_MODE" "$SITE" <<'V3_ALONE'
import importlib.metadata as md
import pathlib
import re
import sys

folder, packages = pathlib.Path(sys.argv[1]), sys.argv[2:]
held = sorted(p.name for p in folder.iterdir())
if held != ["tinfoil", "tinfoil-0.16.1.dist-info"]:
    sys.exit(f"the V3 verifier's folder holds {held}, not tinfoil 0.16.1 alone")


def norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def version(text):
    return tuple(int(part) for part in re.findall(r"\d+", text))


have = {}
for path in reversed(packages):     # private-mode/ ahead of site-packages, as at run time
    for dist in md.distributions(path=[path]):
        have[norm(dist.metadata["Name"])] = dist.version
(dist,) = md.distributions(path=[str(folder)])
for text in dist.requires or []:
    if re.search(r";\s*extra\s*==", text):
        continue
    found = re.fullmatch(r"([A-Za-z0-9_.-]+)>=([0-9.]+)", text.strip())
    if not found:
        sys.exit(f"tinfoil 0.16.1 asks for {text!r}, which this build doesn't read")
    name, floor = norm(found.group(1)), found.group(2)
    if name not in have or version(have[name]) < version(floor):
        sys.exit(f"tinfoil 0.16.1 needs {text}; the image has {name} {have.get(name)}")
print("  tinfoil 0.16.1 alone, what it asks for in the image")
V3_ALONE
# And it runs as the app runs it: the image's own Python, the app's own runner, the
# folder above and private-mode/ after it, verifying the recorded V3 document as of when
# it was received; its post-quantum key loads with the bundled cryptography; and the
# client's own tinfoil is still the relay's 0.15.0. (What it compiles here is removed
# with every other __pycache__ below, before the image's bytecode is made.)
"$PYTHON" -I -B - "$TINFOIL_V3" "$REPO/tests/data/tinfoil" <<'V3_RUNS'
import datetime as dt
import importlib.metadata as md
import json
import pathlib
import sys

import mediabrowser  # noqa: F401  (puts private-mode/ first, as the app does)
from mediabrowser.core import sealed, tinfoil_v3

folder, data = sys.argv[1], pathlib.Path(sys.argv[2])
record = json.loads((data / "v3_capture.json").read_text(encoding="utf-8"))
facts = tinfoil_v3.verify((data / "v3_document.json").read_bytes(),
                          bytes.fromhex(record["nonce"]), folder,
                          paths=sealed.client_folders(),
                          at=dt.datetime.fromisoformat(record["received_at"]))
key, suite = tinfoil_v3.sealing_key(facts)
if suite != tinfoil_v3.MLKEM768_X25519:
    sys.exit(f"the recorded document's key seals with {suite}, not post-quantum")
if md.version("tinfoil") != "0.15.0":
    sys.exit(f"the client's own tinfoil is {md.version('tinfoil')}, not the relay's 0.15.0")
print(f"  V3 verifier: {facts.code_tag} on {facts.hardware}, sealed {suite}")
V3_RUNS

log "No telemetry"
# No package that exists to send telemetry is shipped (no_telemetry.DENIED_DISTRIBUTIONS:
# the locks are held to the same list by tests/test_no_telemetry.py): in the image's own
# site-packages, Privacy Mode's client or Tinfoil's V3 verifier, the build stops, naming
# them. Checked with the commit's own copy of the module.
"$PYTHON" -I - "$REPO/mediabrowser/no_telemetry.py" "$SITE" "$PRIVATE_MODE" "$TINFOIL_V3" <<'NO_TELEMETRY'
import importlib.metadata, importlib.util, sys
spec = importlib.util.spec_from_file_location("no_telemetry", sys.argv[1])
no_telemetry = importlib.util.module_from_spec(spec)
spec.loader.exec_module(no_telemetry)
names = [d.metadata["Name"] for d in importlib.metadata.distributions(path=sys.argv[2:])]
found = no_telemetry.denied(names)
if found:
    sys.exit("The AppImage would carry packages that send telemetry: " + ", ".join(found))
print(f"  none of {len(names)} packages sends telemetry")
NO_TELEMETRY

log "Trimming what the app never loads"
QT="$SITE/PySide6"
# Qt's developer tools and headers: designer, linguist, the QML tooling.
rm -rf "$QT"/{include,typesystems,glue,scripts,examples,doc} \
       "$QT"/{assistant,designer,linguist,lrelease,lupdate,qmlformat,qmllint,qmlls,balsam,balsamui} \
       "$QT"/Qt/libexec "$QT"/Qt/plugins/designer "$QT"/Qt/plugins/qmltooling
# QML and Quick: a Qt Widgets app never loads any of it, and it is about a
# third of what PySide6-Essentials weighs. The smoke test below is what makes
# removing this safe to keep doing - it builds the real window, so anything
# that turns out to need these fails the build rather than the user.
rm -rf "$QT/Qt/qml" "$QT/Qt/plugins/scenegraph" "$QT/Qt/plugins/qmllint"
rm -f "$QT"/Qt/lib/libQt6Qml*.so.6* "$QT"/Qt/lib/libQt6Quick*.so.6* \
      "$QT"/Qt/lib/libQt6Labs*.so.6* \
      "$QT"/QtQml*.abi3.so "$QT"/QtQuick*.abi3.so
"$PYTHON" -s -m pip uninstall --quiet --yes pip setuptools wheel 2>/dev/null || true

log "Leaving out where it was built"
# pip's scripts name the build's own interpreter - on the #! line, or (for a
# path too long for one) on the line after a #!/bin/sh. pyside6-uic and the
# rest: the app never runs them, and they couldn't run from the AppImage
# anyway. Out they go, with their lines in each package's RECORD, and so
# does the record of the folder the app was installed from.
BIN="$APPDIR/opt/python3.12/bin"
for script in "$BIN"/*; do
    if [ -f "$script" ] && [ ! -L "$script" ] && head -c 2 "$script" | grep -q '#!' \
            && grep -qF "$APPDIR" "$script"; then
        rm -f "$script"
        name="$(basename "$script")"
        sed -i "\|/bin/$name,|d" "$SITE"/*.dist-info/RECORD
    fi
done
for record in "$SITE"/*.dist-info/direct_url.json; do
    [ -e "$record" ] || continue
    sed -i '\|direct_url.json,|d' "$(dirname "$record")/RECORD"
    rm -f "$record"
done
find "$APPDIR" -name "__pycache__" -type d -prune -exec rm -rf {} +
# Everything Python loads, compiled here: the standard library and every
# package, not only the app. The AppImage is read-only, so a module without
# its .pyc is compiled again on every launch and never kept - which was
# most of the time Python took to start (0.7s against 0.3s to the first
# paint, before reading anything out of the compressed image).
# Hash-checked rather than timestamped: a .pyc stays valid whatever time its
# source is given below, and names no build folder (-s/-p).
STDLIB="$("$PYTHON" -s -c 'import sysconfig; print(sysconfig.get_paths()["stdlib"])')"
"$PYTHON" -s -m compileall -q --invalidation-mode unchecked-hash \
    -s "$APPDIR" -p / "$STDLIB" >/dev/null
# site-packages sits inside the standard library's folder; if it ever moved
# out, the app would quietly go back to compiling itself on every launch.
[ -f "$SITE/mediabrowser/gui/__pycache__/app.cpython-312.pyc" ] \
    || { echo "site-packages ($SITE) wasn't compiled with the standard library" >&2; exit 1; }
# Privacy Mode's client is beside the standard library, not in it: the same,
# or its 1,200 modules would be compiled again each time it's first used.
"$PYTHON" -s -m compileall -q --invalidation-mode unchecked-hash \
    -s "$APPDIR" -p / "$PRIVATE_MODE" >/dev/null
[ -f "$PRIVATE_MODE/tinfoil/__pycache__/__init__.cpython-312.pyc" ] \
    || { echo "Privacy Mode's client ($PRIVATE_MODE) wasn't compiled" >&2; exit 1; }
# And Tinfoil's V3 verifier, which its process loads on every attestation.
"$PYTHON" -s -m compileall -q --invalidation-mode unchecked-hash \
    -s "$APPDIR" -p / "$TINFOIL_V3" >/dev/null
[ -f "$TINFOIL_V3/tinfoil/verifier/__pycache__/__init__.cpython-312.pyc" ] \
    || { echo "Tinfoil's V3 verifier ($TINFOIL_V3) wasn't compiled" >&2; exit 1; }

log "Smoke test"
# Builds the actual window offscreen, with its own data directory so the
# build neither reads nor writes the library of whoever is running it. An
# import check alone would miss a trimmed Qt library or a stylesheet left
# out of the package data - both of which look fine until the app is opened.
# Nor the keyring of whoever runs it: the window reads the AI's and setlist.fm's
# keys as it opens, and on a build host whose login keyring is locked, with no one
# to answer its unlock prompt, that waited for ever (a lab host, Nov 16 2026).
SMOKE_HOME="$BUILD/smoke-home"
rm -rf "$SMOKE_HOME" && mkdir -p "$SMOKE_HOME"
QT_QPA_PLATFORM=offscreen XDG_DATA_HOME="$SMOKE_HOME" \
PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring \
LD_LIBRARY_PATH="$APPDIR/usr/lib/x11" "$PYTHON" -s -c "
from mediabrowser.gui.app import build_app, load_stylesheet
from mediabrowser.gui.main_window import MainWindow

assert len(load_stylesheet()) > 1000, 'style.qss missing from the build'
app = build_app(['mediabrowser'])
window = MainWindow()
window.show()
window.refresh_library()
window.set_view(1)
window.search.setText('x')
window.refresh_library()
window.player.stop()
print('  window builds, both views render, search runs')
"
rm -rf "$SMOKE_HOME"

log "X11 helper libraries (Debian 11)"
# Their own folder, the only one AppRun puts on LD_LIBRARY_PATH. usr/lib holds
# the Python base's libraries (an old liblzma, libtinfo, OpenSSL 1.1), which
# Python finds through its RUNPATH; exported, they would override the system's
# copies for everything Qt loads, libsystemd included.
X11LIB="$APPDIR/usr/lib/x11"
mkdir -p "$X11LIB" "$CACHE/debs"
# A .deb is an ar archive whose data.tar.* holds its files. Unpacked by the
# Python set up above rather than by dpkg-deb, which only Debian's family has:
# the build runs on Arch and Fedora too (a lab host, or anyone checking a
# release by building it).
unpack_deb() {
    "$PYTHON" -I -c '
import io, sys, tarfile
deb, into = sys.argv[1], sys.argv[2]
with open(deb, "rb") as handle:
    data = handle.read()
if data[:8] != b"!<arch>\n":
    sys.exit(deb + " is not a .deb")
at = 8
while at + 60 <= len(data):
    name = data[at:at + 16].decode("ascii").strip().rstrip("/")
    size = int(data[at + 48:at + 58].decode("ascii"))
    if name.startswith("data.tar"):
        with tarfile.open(fileobj=io.BytesIO(data[at + 60:at + 60 + size])) as tar:
            tar.extractall(into, filter="tar")
        sys.exit(0)
    at += 60 + size + (size & 1)
sys.exit(deb + ": no data.tar in it")
' "$1" "$2"
}
for entry in "${DEBIAN_LIBS[@]}"; do
    read -r path sum <<<"$entry"
    deb="$CACHE/debs/$(basename "$path")"
    fetch "$DEBIAN_POOL/$path" "$deb" "$sum"
    rm -rf "$CACHE/debs/x" && unpack_deb "$deb" "$CACHE/debs/x"
    cp -a "$CACHE"/debs/x/usr/lib/x86_64-linux-gnu/*.so.* "$X11LIB/"
done
rm -rf "$CACHE/debs/x"

log "Launcher, desktop entry, icon"
# GTK 3 (Cinnamon's menu and icon chooser, among others) loads an icon from
# its bytes alone, and the MIME database calls it SVG only if "<svg" is in
# the first 256. The icon once opened with a long comment, and Cinnamon
# showed no icon at all while Gear Lever, which goes by the name, showed it.
if ! head -c 256 "$REPO/packaging/mediabrowser.svg" | grep -qF '<svg'; then
    echo "packaging/mediabrowser.svg: the <svg> tag must start in the first 256 bytes" >&2
    echo "or desktops that sniff the icon's type won't show it; move comments inside it" >&2
    exit 1
fi
install -m 755 "$HERE/AppRun" "$APPDIR/AppRun"
cp "$REPO/packaging/mediabrowser.svg" "$APPDIR/mediabrowser.svg"
mkdir -p "$APPDIR/usr/share/doc/mediabrowser"
cp "$REPO/LICENSE" "$APPDIR/usr/share/doc/mediabrowser/LICENSE"
ln -sf mediabrowser.svg "$APPDIR/.DirIcon"
mkdir -p "$APPDIR/usr/share/icons/hicolor/scalable/apps"
cp "$REPO/packaging/mediabrowser.svg" "$APPDIR/usr/share/icons/hicolor/scalable/apps/mediabrowser.svg"
# The repo's entry, minus its template comments, with the AppImage's own
# launcher and an icon. Integration tools rewrite Exec to the AppImage's path.
grep -v '^#' "$REPO/mediabrowser.desktop" \
    | sed 's|^Exec=.*|Exec=mediabrowser|' > "$APPDIR/mediabrowser.desktop"
echo "Icon=mediabrowser" >> "$APPDIR/mediabrowser.desktop"
# What AppImage managers (Gear Lever, AppImageLauncher) show as the version;
# the filename alone is lost as soon as they rename the file on integration.
echo "X-AppImage-Version=$VERSION" >> "$APPDIR/mediabrowser.desktop"

log "Checking the result"
# Every ELF inside must run on the glibc floor.
floor="$(find "$APPDIR" -type f \( -name '*.so*' -o -perm -u+x \) -exec sh -c \
    'file -b "$1" | grep -q ELF && objdump -T "$1" 2>/dev/null' _ {} \; \
    | grep -o 'GLIBC_[0-9][0-9.]*' | sed 's/GLIBC_//' | sort -uV | tail -1)"
echo "highest glibc symbol needed: $floor"
if [ "$(printf '%s\n%s\n' "$floor" "$GLIBC_FLOOR" | sort -V | tail -1)" != "$GLIBC_FLOOR" ]; then
    echo "something inside needs glibc $floor, above the $GLIBC_FLOOR floor" >&2
    exit 1
fi
# The xcb plugin's libraries must all resolve from the AppImage or the core X
# libraries every X11 desktop has.
missing="$(LD_LIBRARY_PATH="$X11LIB" ldd "$QT/Qt/plugins/platforms/libqxcb.so" | grep 'not found' || true)"
if [ -n "$missing" ]; then
    echo "the xcb plugin can't resolve: $missing" >&2
    exit 1
fi
# And not just here: what they need must be carried, or be what even a desktop
# with no X11 session has (Ubuntu 26.04 GNOME has no libxcb-xkb1).
"$HERE/check-x11-libs.sh" "$APPDIR"

# The bundled OpenSSL finds no CA certificates by itself (its compiled-in
# paths belong to the distribution it was built on), so AppRun points it at
# the host's trust store. Without that, MusicBrainz search and cover art both
# fail with "unable to get local issuer certificate" - and only once the app
# is running, which is how it got shipped that way the first time.
#
# This runs AppRun's own probe rather than a copy of it: the launcher is
# copied with its last line swapped for the check below, so the two cannot
# drift apart.
CA_PY="$BUILD/ca_check.py"
cat > "$CA_PY" <<'CACHECK'
import ssl
import sys

count = len(ssl.create_default_context().get_ca_certs())
print("  %d CA certificates visible to the bundled Python" % count)
sys.exit(0 if count else 1)
CACHECK
CA_CHECK="$APPDIR/.ca-check.sh"
sed "s|^exec .*|exec \\"\\$PYTHON\\" -s '$CA_PY'|" "$APPDIR/AppRun" > "$CA_CHECK"
chmod +x "$CA_CHECK"
if ! "$CA_CHECK"; then
    echo "the bundled Python trusts no certificate authorities" >&2
    echo "AppRun's CA probe found no readable trust store on this machine" >&2
    rm -f "$CA_CHECK" "$CA_PY"
    exit 1
fi
rm -f "$CA_CHECK" "$CA_PY"

log "Packing"
if leaked="$(grep -rlF "$REPO" "$APPDIR")"; then
    echo "these name the folder the build ran in:" >&2
    echo "$leaked" >&2
    exit 1
fi
# One time, and one set of permissions, for everything.
chmod -R u+rw,go-w,a+rX "$APPDIR"
find "$APPDIR" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
fetch "$APPIMAGETOOL_URL" "$CACHE/$APPIMAGETOOL" "$APPIMAGETOOL_SHA256"
fetch "$RUNTIME_URL" "$CACHE/$RUNTIME" "$RUNTIME_SHA256"
chmod +x "$CACHE/$APPIMAGETOOL"
rm -f "$OUTPUT"
ARCH=x86_64 VERSION="$VERSION" APPIMAGE_EXTRACT_AND_RUN=1 "$CACHE/$APPIMAGETOOL" \
    --no-appstream --runtime-file "$CACHE/$RUNTIME" \
    --mksquashfs-opt -all-root --mksquashfs-opt -no-xattrs \
    "$APPDIR" "$OUTPUT" >/dev/null
touch -d "@$SOURCE_DATE_EPOCH" "$OUTPUT"
(cd "$DIST" && sha256sum "$(basename "$OUTPUT")" > "$(basename "$OUTPUT").sha256")
echo
echo "Built $OUTPUT ($(du -h "$OUTPUT" | cut -f1))"
cat "$OUTPUT.sha256"
echo
echo "Attach only the AppImage and its .sha256 to the v$VERSION release: the Python base"
echo "stays where PYTHON_FALLBACK_URL names (a second AppImage hides the app from AppImage managers)."
