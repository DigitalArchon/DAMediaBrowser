#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
#
# Install the client that Privacy Mode's end-to-end encrypted models need, for running
# DA Media Browser from source. The AppImage already carries it.
#
# nano-gpt's private/* models are sealed on this machine to their attested enclave with
# Tinfoil's own SDK (mediabrowser/core/sealed.py). No distribution packages it, and what
# it pulls in - cryptography, requests, urllib3 - is newer than distributions ship, so it
# goes into a directory of its own that the app puts first on its path
# (mediabrowser/core/vendored.py):
#
#   ${XDG_DATA_HOME:-~/.local/share}/da-media-browser/private-mode
#
# Only what packaging/private-mode.lock names is installed, only as prebuilt wheels, and
# only if every file matches its pinned sha256. Nothing is installed system-wide, and
# nothing from nano-gpt is involved. TEE/ models need none of this.
#
# Beside it goes Tinfoil's V3 verifier, which Tinfoil's own API is attested with:
# tinfoil 0.16.1 alone, from packaging/tinfoil-v3.lock, the same way, into
#
#   ${XDG_DATA_HOME:-~/.local/share}/da-media-browser/tinfoil-v3
#
# It cannot share a process with the tinfoil 0.15.0 above, which nano-gpt's relay still
# needs, so the app runs it in a process of its own (mediabrowser/core/tinfoil_v3.py). It
# is put in place only once it has verified a recorded V3 document (tests/data/tinfoil/)
# on the packages installed above.
#
# Usage:
#   tools/install-private-mode.sh            install, or reinstall from the current locks
#   tools/install-private-mode.sh --remove   delete them again
#
# Only an install of its own is ever replaced or removed: a folder at either place that
# holds anything else is left as it is, and the script says so and stops.
#
# Restart the app afterwards: the directory is put on the path at startup.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK="$ROOT/packaging/private-mode.lock"
DATA="${XDG_DATA_HOME:-$HOME/.local/share}/da-media-browser"
DEST="$DATA/private-mode"
V3_LOCK="$ROOT/packaging/tinfoil-v3.lock"
V3_DEST="$DATA/tinfoil-v3"
PYTHON="${PYTHON:-python3}"

# Whether FOLDER is missing, empty, or an install this script makes: packages as pip
# --target leaves them, a tinfoil among them, and every name in it one their dist-info
# RECORDs name, or the __pycache__ and bin that imports and pip leave. A folder that
# holds anything else is someone else's, and is never replaced or removed.
RECOGNISE='
import csv, os, sys
folder = sys.argv[1]
if os.path.islink(folder):
    sys.exit("it is a link")
if not os.path.isdir(folder):
    sys.exit("it is not a folder")
names = os.listdir(folder)
claimed, dists = {"__pycache__", "bin"}, set()
for name in names:
    record = os.path.join(folder, name, "RECORD")
    if name.endswith(".dist-info") and os.path.isfile(record):
        claimed.add(name)
        dists.add(name.split("-")[0].lower())
        with open(record, newline="", encoding="utf-8") as f:
            for row in csv.reader(f):
                if row and row[0]:
                    claimed.add(os.path.normpath(row[0]).split(os.sep)[0])
if names and "tinfoil" not in dists:
    sys.exit("it holds no install of Tinfoil'"'"'s client")
other = sorted(set(names) - claimed)
if other:
    sys.exit("it holds what no install of it does: " + ", ".join(other[:5]))'

refuse_unless_ours() {
  local why
  [ -e "$1" ] || [ -L "$1" ] || return 0
  if ! why="$("$PYTHON" -I -c "$RECOGNISE" "$1" 2>&1)"; then
    echo "$1 is not an install this script made (${why:-not recognised}), so it is left" >&2
    echo "as it is and nothing was changed. Move it elsewhere, then run this again." >&2
    exit 1
  fi
}

if [ "${1-}" = "--remove" ]; then
  refuse_unless_ours "$DEST"
  refuse_unless_ours "$V3_DEST"
  rm -rf -- "$DEST" "$V3_DEST"
  echo "Removed $DEST and $V3_DEST"
  exit 0
fi
if [ $# -gt 0 ]; then
  sed -n '5,37p' "${BASH_SOURCE[0]}" | sed 's/^# \?//'
  exit 2
fi

[ -f "$LOCK" ] || { echo "Missing $LOCK" >&2; exit 1; }
if ! "$PYTHON" -m pip --version >/dev/null 2>&1; then
  echo "pip is needed to install from the lock: sudo apt install python3-pip" >&2
  exit 1
fi
version="$("$PYTHON" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
if [ "$version" != "3.12" ]; then
  echo "Note: the lock was made for Python 3.12 and this is $version; if a wheel is" >&2
  echo "missing for it, pip will say so and nothing will be installed." >&2
fi

refuse_unless_ours "$DEST"
refuse_unless_ours "$V3_DEST"

# Each install goes into a folder of its own made beside the old one, then is swapped in
# by renaming: the old install is renamed aside first, kept until the new one is in
# place and checked, and put back if it can't be or doesn't check out. A failed or
# interrupted install leaves whatever was there before; nothing is deleted but what
# this run made, and the old install it replaced.
mkdir -p "$DATA"
staging="" v3_staging="" swapped="" aside=""

# swap NEW TARGET: NEW in TARGET's place, the old install (if any) kept in $aside. (Called
# in an if, where set -e does not apply: every step is checked here.)
swap() {
  aside=""
  if [ -e "$2" ]; then
    aside="$(mktemp -d "$DATA/.$(basename "$2").old.XXXXXX")" || { aside=""; return 1; }
    if ! mv -T -- "$2" "$aside/install"; then
      rmdir -- "$aside"; aside=""; return 1
    fi
  fi
  swapped="$2"
  if ! mv -T -- "$1" "$2"; then
    undo_swap; return 1
  fi
}

# The swap made, kept: the old install it replaced removed.
keep_swap() {
  if [ -n "$aside" ]; then rm -rf -- "$aside"; fi
  swapped="" aside=""
}

# The swap made, undone: the new install taken out (it is this run's) and the old one put
# back where it was. Where that can't be done, the old one is left where it was put aside,
# and said.
undo_swap() {
  local target="$swapped" out
  [ -n "$target" ] || return 0
  swapped=""
  if [ -e "$target" ]; then
    if out="$(mktemp -d "$DATA/.$(basename "$target").failed.XXXXXX")" &&
       mv -T -- "$target" "$out/install"; then
      rm -rf -- "$out"
    else
      [ -z "${out-}" ] || rmdir -- "$out" 2>/dev/null || true
      [ -z "$aside" ] || echo "The old install is kept in $aside/install." >&2
      aside=""; return 1
    fi
  fi
  if [ -n "$aside" ]; then
    if mv -T -- "$aside/install" "$target"; then
      rmdir -- "$aside"
    else
      echo "The old install is kept in $aside/install." >&2
    fi
  fi
  aside=""
}

cleanup() {
  undo_swap || true
  [ -z "$staging" ] || rm -rf -- "$staging"
  [ -z "$v3_staging" ] || rm -rf -- "$v3_staging"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP

staging="$(mktemp -d "$DATA/.private-mode.new.XXXXXX")"
echo "Installing $(grep -c '==' "$LOCK") pinned packages into $DEST"
# Nothing of this machine's pip settings applies. --isolated leaves out the PIP_
# variables - PIP_INDEX_URL or PIP_TRUSTED_HOST would have fetched from another index,
# or over plain http - and the user's pip.conf; a PIP_CONFIG_FILE of /dev/null, every
# other file pip reads settings from, which --isolated does not. The hashes refuse
# anything but the locked wheels wherever they come from; this keeps them coming from
# PyPI, over https.
PIP_CONFIG_FILE=/dev/null "$PYTHON" -m pip install --quiet --isolated \
  --disable-pip-version-check --no-input \
  --require-hashes --only-binary :all: --no-deps --no-compile \
  --target "$staging" -r "$LOCK"

if ! swap "$staging" "$DEST"; then
  echo "The new install could not be put in place; $DEST is as it was." >&2
  exit 1
fi
staging=""

# The same check the app makes (sealed.available), in a fresh interpreter. The checkout's
# folder is handed to it as an argument, not written into its code, so a folder named
# with a ' in it can't break the check or run what follows it as Python.
if ! "$PYTHON" -c '
import sys; sys.path.insert(0, sys.argv[1])
import mediabrowser
from mediabrowser.core import sealed, vendored
ok, message = sealed.available()
print(("ok: " if ok else "FAILED: ") + message + " from " + str(vendored.location()))
sys.exit(0 if ok else 1)' "$ROOT"; then
  if undo_swap; then
    echo "The new install was taken out again; $DEST is as it was." >&2
  fi
  exit 1
fi
keep_swap

# Tinfoil's V3 verifier, the same way: beside the old one, checked, then swapped in.
v3_staging="$(mktemp -d "$DATA/.tinfoil-v3.new.XXXXXX")"
echo "Installing Tinfoil's V3 verifier (tinfoil 0.16.1 alone) into $V3_DEST"
PIP_CONFIG_FILE=/dev/null "$PYTHON" -m pip install --quiet --isolated \
  --disable-pip-version-check --no-input \
  --require-hashes --only-binary :all: --no-deps --no-compile \
  --target "$v3_staging" -r "$V3_LOCK"
# The recorded V3 document, verified as of when it was received, as the app verifies one:
# tinfoil 0.16.1 from the new folder, in a process of its own, on the packages installed
# above; and its post-quantum key loading with their cryptography. The checkout's folders
# are handed over as arguments, never written into the code.
if ! "$PYTHON" -I -c '
import datetime as dt, importlib.util, json, sys
from pathlib import Path
root, folder, packages = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
sys.path.insert(0, packages)
spec = importlib.util.spec_from_file_location(
    "tinfoil_v3", root / "mediabrowser" / "core" / "tinfoil_v3.py")
tinfoil_v3 = sys.modules["tinfoil_v3"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tinfoil_v3)
problem = tinfoil_v3.folder_problem(folder)
if problem:
    sys.exit("FAILED: the folder pip made is not right: " + problem)
data = root / "tests" / "data" / "tinfoil"
record = json.loads((data / "v3_capture.json").read_text(encoding="utf-8"))
try:
    facts = tinfoil_v3.verify((data / "v3_document.json").read_bytes(),
                              bytes.fromhex(record["nonce"]), folder, paths=[packages],
                              at=dt.datetime.fromisoformat(record["received_at"]))
    key, suite = tinfoil_v3.sealing_key(facts)
except tinfoil_v3.V3Error as e:
    sys.exit("FAILED: it does not verify the recorded document: " + str(e))
print("ok: tinfoil " + tinfoil_v3.TINFOIL_VERSION + " verified the recorded document ("
      + facts.code_tag + ", " + facts.hardware + "), sealing " + suite)' \
    "$ROOT" "$v3_staging" "$DEST"; then
  echo "Tinfoil's V3 verifier was not installed; $V3_DEST is as it was. Tinfoil's own" >&2
  echo "models need it; nano-gpt's private/ models do not." >&2
  exit 1
fi
if ! swap "$v3_staging" "$V3_DEST"; then
  echo "Tinfoil's V3 verifier could not be put in place; $V3_DEST is as it was." >&2
  exit 1
fi
v3_staging=""
keep_swap
echo "Restart DA Media Browser to use end-to-end encrypted models."
