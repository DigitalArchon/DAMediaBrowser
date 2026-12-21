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
# Restart the app afterwards: the directory is put on the path at startup.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOCK="$ROOT/packaging/private-mode.lock"
DEST="${XDG_DATA_HOME:-$HOME/.local/share}/da-media-browser/private-mode"
V3_LOCK="$ROOT/packaging/tinfoil-v3.lock"
V3_DEST="${XDG_DATA_HOME:-$HOME/.local/share}/da-media-browser/tinfoil-v3"
PYTHON="${PYTHON:-python3}"

if [ "${1-}" = "--remove" ]; then
  rm -rf "$DEST" "$V3_DEST"
  echo "Removed $DEST and $V3_DEST"
  exit 0
fi
if [ $# -gt 0 ]; then
  sed -n '5,34p' "${BASH_SOURCE[0]}" | sed 's/^# \?//'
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

# Into a fresh directory beside the old one, then swapped in: a failed or interrupted
# install leaves whatever was there before untouched.
staging="$DEST.new"
rm -rf "$staging"
mkdir -p "$(dirname "$DEST")"
trap 'rm -rf "$staging"' EXIT

echo "Installing $(grep -c '==' "$LOCK") pinned packages into $DEST"
"$PYTHON" -m pip install --quiet --disable-pip-version-check --no-input \
  --require-hashes --only-binary :all: --no-deps --no-compile \
  --target "$staging" -r "$LOCK"

rm -rf "$DEST"
mv "$staging" "$DEST"
trap - EXIT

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
  exit 1
fi

# Tinfoil's V3 verifier, the same way: beside the old one, checked, then swapped in.
v3_staging="$V3_DEST.new"
rm -rf "$v3_staging"
trap 'rm -rf "$v3_staging"' EXIT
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
rm -rf "$V3_DEST"
mv "$v3_staging" "$V3_DEST"
trap - EXIT
echo "Restart DA Media Browser to use end-to-end encrypted models."
