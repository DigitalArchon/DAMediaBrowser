# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""tools/install-private-mode.sh, run whole, with a stand-in for pip and for the two checks
it makes of what it installed; everything else it runs is real. And the pip it runs,
asked what settings it reads. From DA Assistant's tests/test_build_scripts.py (77e23c4,
a68396f). Nothing here uses the network."""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "install-private-mode.sh"

STAND_IN_PYTHON = r"""#!/bin/bash
# The Python the installer is given, for these tests: pip and the installer's two checks
# are played here; everything else is the real Python.
case "$1 $2 $3" in
  "-m pip --version") echo "pip (stand-in)"; exit 0 ;;
  "-m pip install")
    echo "pip $*" >> "$FAKE_LOG"
    [ -z "${FAKE_PIP_FAILS-}" ] || { echo "ERROR: refused (stand-in)" >&2; exit 1; }
    target="" lock=""
    while [ $# -gt 0 ]; do
      case "$1" in --target) target=$2; shift ;; -r) lock=$2; shift ;; esac; shift
    done
    case "$lock" in *tinfoil-v3.lock) names="tinfoil" ;; *) names="tinfoil cryptography" ;; esac
    mkdir -p "$target"
    for name in $names; do
      mkdir -p "$target/$name" "$target/$name-9.9.dist-info"
      echo new > "$target/$name/__init__.py"
      printf '%s/__init__.py,,\n%s-9.9.dist-info/RECORD,,\n' "$name" "$name" \
        > "$target/$name-9.9.dist-info/RECORD"
    done
    exit 0 ;;
esac
for arg; do
  case "$arg" in
    *sealed.available*)
      echo "check" >> "$FAKE_LOG"
      [ -z "${FAKE_CHECK_FAILS-}" ] || { echo "FAILED: stand-in"; exit 1; }
      echo "ok: stand-in"; exit 0 ;;
    *tinfoil_v3.verify*)
      echo "verify" >> "$FAKE_LOG"
      [ -z "${FAKE_VERIFY_FAILS-}" ] || { echo "FAILED: stand-in" >&2; exit 1; }
      echo "ok: stand-in"; exit 0 ;;
  esac
done
exec "$REAL_PYTHON" "$@"
"""

# A mv that cannot put a new install in place (a full disk, say): any staging folder.
FAILING_MV = r"""#!/bin/bash
n=$#
for ((i = 1; i < n; i++)); do
  case "$(basename -- "${!i}")" in *private-mode.new*|*tinfoil-v3.new*) exit 1 ;; esac
done
exec /bin/mv "$@"
"""


class TheInstallReplacesOnlyWhatItMade(unittest.TestCase):
    """tools/install-private-mode.sh, run whole with a stand-in for pip and its checks.
    It removed its folders with rm -rf whatever they held, staged in a fixed ".new"
    folder beside them that it emptied first, and took the old install away before the
    new one was in place: a folder of the user's at either name was deleted, and a
    failed swap or check left no install at all."""

    def setUp(self):
        self.top = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.top, True)
        self.bin = self.top / "bin"
        self.bin.mkdir()
        python = self.bin / "python"
        python.write_text(STAND_IN_PYTHON)
        python.chmod(0o755)
        self.data = self.top / "data" / "da-media-browser"
        self.data.mkdir(parents=True)
        self.pm, self.v3 = self.data / "private-mode", self.data / "tinfoil-v3"
        self.log = self.top / "log"
        self.log.touch()
        self.env = dict(os.environ, XDG_DATA_HOME=str(self.top / "data"), PYTHON=str(python),
                        REAL_PYTHON=sys.executable, FAKE_LOG=str(self.log))

    def run_script(self, *args, **env):
        return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True,
                              timeout=120, env=dict(self.env, **env))

    def install(self, folder, names, mark="old"):
        """An install as pip --target leaves one, its files saying `mark`."""
        for name in names:
            (folder / name).mkdir(parents=True)
            (folder / name / "__init__.py").write_text(mark)
            (folder / f"{name}-1.0.dist-info").mkdir()
            (folder / f"{name}-1.0.dist-info" / "RECORD").write_text(
                f"{name}/__init__.py,,\n{name}-1.0.dist-info/RECORD,,\n")
        (folder / "__pycache__").mkdir()            # what imports from it leave
        (folder / "bin").mkdir()

    def installed(self):
        self.install(self.pm, ("tinfoil", "cryptography"))
        self.install(self.v3, ("tinfoil",))

    def mark(self, folder):
        return (folder / "tinfoil" / "__init__.py").read_text().strip()

    def mine(self, folder):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "notes.txt").write_text("mine")
        return folder / "notes.txt"

    def beside(self):
        return sorted(p.name for p in self.data.iterdir())

    def test_remove_takes_its_own_installs(self):
        self.installed()
        done = self.run_script("--remove")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.beside(), [])

    def test_remove_leaves_a_folder_it_did_not_make(self):
        self.install(self.v3, ("tinfoil",))
        for folder in (self.pm, self.v3):           # the user's, or theirs and an install
            with self.subTest(folder=folder.name):
                notes = self.mine(folder)
                done = self.run_script("--remove")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(str(folder), done.stderr)
                self.assertEqual(notes.read_text(), "mine")
                self.assertTrue((self.v3 / "tinfoil").is_dir())    # nothing removed at all
                notes.unlink()

    def test_an_install_does_not_replace_a_folder_it_did_not_make(self):
        self.install(self.v3, ("tinfoil",))
        for folder in (self.pm, self.v3):
            with self.subTest(folder=folder.name):
                notes = self.mine(folder)
                done = self.run_script()
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(str(folder), done.stderr)
                self.assertEqual(notes.read_text(), "mine")
                self.assertNotIn("pip", self.log.read_text())    # refused before anything
                notes.unlink()

    def test_folders_beside_it_are_left_alone(self):
        self.installed()
        kept = [self.mine(self.data / "private-mode.new"), self.mine(self.data / "tinfoil-v3.new")]
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual([k.read_text() for k in kept], ["mine", "mine"])
        self.assertEqual(self.beside(), ["private-mode", "private-mode.new", "tinfoil-v3",
                                         "tinfoil-v3.new"])

    def test_a_good_install_takes_the_old_ones_place_and_leaves_nothing_beside(self):
        self.installed()
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("new", "new"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_a_first_install_goes_in_where_nothing_was(self):
        self.pm.mkdir()                             # an empty folder is nothing to keep
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("new", "new"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_the_old_install_stays_when_pip_fails(self):
        self.installed()
        done = self.run_script(FAKE_PIP_FAILS="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("old", "old"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_the_old_install_stays_when_the_new_one_fails_its_check(self):
        self.installed()
        done = self.run_script(FAKE_CHECK_FAILS="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("old", "old"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_the_old_verifier_stays_when_the_new_one_does_not_verify(self):
        self.installed()
        done = self.run_script(FAKE_VERIFY_FAILS="1")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.mark(self.v3), "old")
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])

    def test_the_old_install_is_put_back_when_the_new_one_cannot_be_put_in_place(self):
        self.installed()
        mv = self.bin / "mv"
        mv.write_text(FAILING_MV)
        mv.chmod(0o755)
        done = self.run_script(PATH=f"{self.bin}:{os.environ['PATH']}")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual((self.mark(self.pm), self.mark(self.v3)), ("old", "old"))
        self.assertEqual(self.beside(), ["private-mode", "tinfoil-v3"])


class TheInstallTakesNothingFromThisMachinesPip(unittest.TestCase):
    """pip ran with this machine's settings for Privacy Mode's client: PIP_INDEX_URL,
    PIP_TRUSTED_HOST or a pip.conf naming another index, or plain http, applied to the
    install. The hashes held what was installed to the lock; where it came from, and how,
    was the machine's to say. As SealedLore's build installs, and Tinfoil's V3 verifier
    already did."""

    def installs(self):
        """Its two pip installs: Privacy Mode's client, then Tinfoil's V3 verifier."""
        joined = re.sub(r"\\\n\s*", " ", SCRIPT.read_text())
        found = [line.strip() for line in joined.splitlines()
                 if re.search(r"-m pip install\b", line) and not line.lstrip().startswith("#")]
        self.assertEqual(len(found), 2, found)
        return found

    def test_it_runs_isolated_with_no_config_file_and_by_hash(self):
        for command, lock in zip(self.installs(), ('-r "$LOCK"', '-r "$V3_LOCK"'), strict=True):
            self.assertTrue(command.startswith('PIP_CONFIG_FILE=/dev/null "$PYTHON" -m pip '),
                            command)
            for option in ("--isolated", "--require-hashes", "--only-binary :all:",
                           "--no-deps", lock):
                self.assertIn(option, command)
            for option in ("--index-url", "--extra-index-url", "--trusted-host",
                           "--find-links"):
                self.assertNotIn(option, command)

    def test_so_pip_reads_none_of_this_machines_settings(self):
        """What pip reads, asked of pip itself with the script's settings: nothing,
        with an index and an insecure host in the environment and a config file named."""
        try:
            import pip  # noqa: F401
        except ImportError:
            self.skipTest("pip is not installed here")
        folder = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, folder, True)
        config = Path(folder, "pip.conf")
        config.write_text("[global]\nindex-url = http://index.example/simple\n")
        environment = dict(os.environ, PIP_INDEX_URL="http://index.example/simple",
                           PIP_TRUSTED_HOST="index.example", PIP_CONFIG_FILE=str(config),
                           HOME=folder, XDG_CONFIG_HOME=folder)
        seen = subprocess.run([sys.executable, "-m", "pip", "config", "list"],
                              capture_output=True, text=True, timeout=60, env=environment)
        self.assertIn("index.example", seen.stdout)     # as it was
        environment["PIP_CONFIG_FILE"] = "/dev/null"
        seen = subprocess.run([sys.executable, "-m", "pip", "--isolated", "config", "list"],
                              capture_output=True, text=True, timeout=60, env=environment)
        self.assertEqual(seen.returncode, 0, seen.stderr)
        self.assertNotIn("index.example", seen.stdout)


if __name__ == "__main__":
    unittest.main()
