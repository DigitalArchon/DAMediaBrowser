# SPDX-FileCopyrightText: 2026 Digital Archon
# SPDX-License-Identifier: GPL-3.0-or-later
"""No telemetry, and nothing that can turn it on (mediabrowser/no_telemetry.py, the module
every DA app shares byte for byte): what seal() takes out of the environment and sets,
what makes the app refuse to start, which programs get the sealed environment and which
the user's own, the app run end to end in an environment that asks for all of it, and
the packages no lock and no AppImage may hold. From DA Vibe Manager's
tests/test_no_telemetry.py (841bdc0), in this app's shape."""

import ast
import json
import os
import re
import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

from mediabrowser import no_telemetry

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "mediabrowser"
MODULE = PACKAGE / "no_telemetry.py"

# every family of switch, as a user's (or an attacker's) environment might hold it
HOSTILE = {
    "OTEL_EXPORTER_OTLP_ENDPOINT": "http://collector.example:4318", "OTEL_TRACES_EXPORTER": "otlp",
    "OTEL_SDK_DISABLED": "false", "OTEL_PYTHON_TRACER_PROVIDER": "sdk_tracer_provider",
    "OTEL_PROPAGATORS": "not_installed", "OTEL_PYTHON_CONTEXT": "not_installed",
    "FASTAPI_OTEL_AUTO_CONFIGURE": "true", "SENTRY_DSN": "https://key@sentry.example/1",
    "SENTRY_TRACES_SAMPLE_RATE": "1.0", "LOGFIRE_TOKEN": "x", "DD_TRACE_ENABLED": "true",
    "NEW_RELIC_LICENSE_KEY": "x", "CLAUDE_CODE_ENABLE_TELEMETRY": "1", "DO_NOT_TRACK": "0",
    "ANTHROPIC_OPEN_TELEMETRY": "true", "ANTHROPIC_OPEN_TELEMETRY_TRACES_CONTENT_MODE": "content",
    "SSLKEYLOGFILE": "/tmp/keys.log", "NODE_OPTIONS": "--require dd-trace/init",
    "PYDANTIC_DISABLE_PLUGINS": "", "PIP_DISABLE_PIP_VERSION_CHECK": "0",
}


def _off(env) -> dict:
    return {name: env.get(name) for name in no_telemetry.OFF}


OFF_VALUES = {name: value for name, (value, _why) in no_telemetry.OFF.items()}
# What --check-telemetry says when it finds nothing.
FOUND_NOTHING = "DA Media Browser found nothing that would send telemetry"


# --- the module itself ------------------------------------------------------------------


def test_the_module_imports_only_the_standard_library_at_module_level():
    """It runs first, before anything else is imported: nothing it imports may be
    telemetry's way in."""
    tree = ast.parse(MODULE.read_text(encoding="utf-8"))
    names = [a.name for node in tree.body if isinstance(node, ast.Import) for a in node.names]
    names += [node.module for node in tree.body
              if isinstance(node, ast.ImportFrom) and node.module != "__future__"]
    assert names and all(name.split(".")[0] in sys.stdlib_module_names for name in names), names


def test_the_module_names_no_app_of_its_own():
    """Every DA app takes the same copy, byte for byte (tests/test_shared_code.py)."""
    text = MODULE.read_text(encoding="utf-8")
    assert not re.search(r"(?i)mediabrowser|media browser|davibemanager|sealedlore", text)


def test_every_way_the_app_starts_seals_before_anything_else_is_imported():
    """The window (`python -m mediabrowser.gui.app`, AppRun's; the `mediabrowser`
    command; main.py), the build's checks and the tests all import the package first: its
    first statements are the seal, before its other modules and the third-party ones they
    load."""
    tree = ast.parse((PACKAGE / "__init__.py").read_text(encoding="utf-8"))
    body = [node for node in tree.body
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant))]
    assert ast.unparse(body[0]) == "from . import no_telemetry"
    assert ast.unparse(body[1]) == "no_telemetry.seal()"
    apprun = (ROOT / "packaging" / "appimage" / "AppRun").read_text(encoding="utf-8")
    assert 'exec "$PYTHON" -I -m mediabrowser.gui.app "$@"' in apprun


def test_a_hand_built_environment_keeps_what_it_needs_and_loses_every_switch():
    env = no_telemetry.child_environment({**HOSTILE, "PATH": "/usr/bin", "HOME": "/home/u",
                                          "PYTHONPATH": "/srv/app", "OTELLO": "the play"})
    assert env["PATH"] == "/usr/bin" and env["HOME"] == "/home/u" and env["OTELLO"] == "the play"
    assert env["PYTHONPATH"] == "/srv/app", "a path that names no tracer is kept"
    assert not [k for k in env if k.startswith(("OTEL_EXPORTER", "OTEL_PYTHON", "OTEL_PROPAGATORS",
                                                "FASTAPI_OTEL", "SENTRY_", "LOGFIRE_", "DD_",
                                                "NEW_RELIC_"))]
    assert "CLAUDE_CODE_ENABLE_TELEMETRY" not in env and "NODE_OPTIONS" not in env
    assert "SSLKEYLOGFILE" not in env               # every TLS session's keys, for anyone
    assert _off(env) == OFF_VALUES


def test_an_environment_given_nothing_on_purpose_stays_empty():
    """The helpers that look at a share (disk.py, library.py) and Tinfoil's V3 verifier's
    process are given nothing of the app's environment, on purpose: it stays nothing."""
    assert no_telemetry.child_environment({}) == {}


def test_every_switch_and_off_switch_says_why():
    assert all(why.strip() for why in no_telemetry.SWITCHES.values())
    assert all(value and why.strip() for value, why in no_telemetry.OFF.values())


def test_the_process_is_sealed_and_says_what_would_be_wrong(monkeypatch):
    """This test run imported the app, so its environment is sealed: nothing to say. A
    switch put back is named."""
    assert no_telemetry.problems() == []
    monkeypatch.setenv("SENTRY_DSN", "https://key@sentry.example/1")
    monkeypatch.setenv("DO_NOT_TRACK", "0")
    found = no_telemetry.problems()
    assert any(p.startswith("SENTRY_DSN is set") for p in found)
    assert any(p.startswith("DO_NOT_TRACK isn't 1") for p in found)


@pytest.mark.parametrize("names, found", [
    (["opentelemetry-api", "opentelemetry-sdk", "PySide6-Essentials"], ["opentelemetry-sdk"]),
    (["OpenTelemetry_Exporter_OTLP_Proto_HTTP", "opentelemetry-instrumentation-asgi"],
     ["OpenTelemetry_Exporter_OTLP_Proto_HTTP", "opentelemetry-instrumentation-asgi"]),
    (["sentry-sdk", "posthog", "ddtrace", "logfire", "requests"],
     ["ddtrace", "logfire", "posthog", "sentry-sdk"]),
    (["opentelemetry-api", "statsmodels", "segment-tree", "tinfoil", "sigstore"], []),
])
def test_the_packages_that_exist_to_send_telemetry_are_known_by_their_names(names, found):
    assert no_telemetry.denied(names) == found


def test_what_describes_this_computer_is_taken_off_a_request():
    headers = {"X-Stainless-OS": "Linux", "x-stainless-arch": "x64",
               "User-Agent": "python-httpx/0.28.1", "Accept": "*/*"}
    no_telemetry.strip_fingerprints(headers, "SomeApp")
    assert headers == {"Accept": "*/*", "User-Agent": "SomeApp"}


# --- refusing to start, and saying so --------------------------------------------------


def _source_run(tmp_path, *args, sitecustomize=None, extra=None) -> subprocess.CompletedProcess:
    """`python -m mediabrowser.gui.app ARGS` as from source (not -I: PYTHONPATH and its
    sitecustomize are read), with a sitecustomize of the test's own on PYTHONPATH where
    given, as something on the computer could put one there."""
    path = [str(ROOT)]
    if sitecustomize is not None:
        hook = tmp_path / "hook"
        hook.mkdir(exist_ok=True)
        (hook / "sitecustomize.py").write_text(textwrap.dedent(sitecustomize), encoding="utf-8")
        path.insert(0, str(hook))
    env = {"PATH": "", "HOME": str(tmp_path), "LC_ALL": "C.UTF-8",
           "XDG_DATA_HOME": str(tmp_path / "data"), "PYTHONPATH": os.pathsep.join(path),
           "QT_QPA_PLATFORM": "offscreen",
           "DBUS_SESSION_BUS_ADDRESS": "unix:path=/dev/null/no-session-bus-for-tests",
           "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring", **(extra or {})}
    return subprocess.run([sys.executable, "-m", "mediabrowser.gui.app", *args], env=env,
                          cwd=tmp_path, capture_output=True, text=True, timeout=120)


def test_with_telemetry_code_loaded_before_it_the_app_refuses_to_start(tmp_path):
    """OpenTelemetry's auto-instrumentation is a sitecustomize on PYTHONPATH
    (opentelemetry-instrument puts it there): the SDK, loaded before any of the app's code
    ran. The app refuses to start, saying what and why, and opens no window."""
    out = _source_run(tmp_path, "--check-telemetry", sitecustomize="""
        import sys, types
        for name in ("opentelemetry.instrumentation", "opentelemetry.sdk",
                     "opentelemetry.sdk.trace"):
            sys.modules[name] = types.ModuleType(name)
    """)
    assert out.returncode == 1, out.stdout + out.stderr
    assert "This application doesn't start with telemetry code loaded into it" in out.stderr
    assert "opentelemetry.instrumentation" in out.stderr and "opentelemetry.sdk" in out.stderr
    assert "sitecustomize" in out.stderr and "Traceback" not in out.stderr


@pytest.mark.parametrize("set_up", [True, False])
def test_sentry_set_up_before_it_is_refused_and_sentry_merely_there_is_not(tmp_path, set_up):
    """An operating system's own Python may carry Sentry's SDK for a program of its own
    (Proton VPN's, on Mint): there, unused, it is no reason to refuse. Set up, it is."""
    out = _source_run(tmp_path, "--check-telemetry", sitecustomize=f"""
        import sys, types
        sentry = types.ModuleType("sentry_sdk")

        class Client:
            def is_active(self):
                return {set_up}
        sentry.get_client = Client
        sys.modules["sentry_sdk"] = sentry
    """)
    if set_up:
        assert out.returncode == 1 and "sentry_sdk (set up)" in out.stderr, out.stderr
    else:
        assert out.returncode == 0 and FOUND_NOTHING in out.stdout, out.stdout + out.stderr


def test_the_check_says_nothing_is_wrong_in_a_hostile_environment_once_sealed(tmp_path):
    """Every switch set, as an environment might hold them: --check-telemetry, run as from
    source, finds none of them left (seal() took them out first) and every off switch
    set."""
    out = _source_run(tmp_path, "--check-telemetry", extra=HOSTILE)
    assert out.returncode == 0 and FOUND_NOTHING in out.stdout, out.stdout + out.stderr


def test_the_check_says_what_it_found_and_how_far_it_sees(tmp_path, capsys, monkeypatch):
    """What the check prints is read by users: what it found, and that it sees only this
    copy of the app as it runs - never a verdict that nothing is sent (the user's decision
    on the wording, Dec 22 2026)."""
    from mediabrowser.gui import app

    assert app.check_telemetry() == 0
    said = capsys.readouterr().out
    assert said.splitlines() == [
        "DA Media Browser found nothing that would send telemetry: no switch for it is set, "
        "every off switch is, no known telemetry code is loaded.",
        "This checks only this copy of the app as it runs."]
    monkeypatch.setenv("SENTRY_DSN", "https://key@sentry.example/1")
    assert app.check_telemetry() == 1
    said = capsys.readouterr().out
    assert said.startswith("SENTRY_DSN is set") and said.endswith(app.CHECK_SCOPE + "\n")
    for absolute in ("sends no telemetry", "can switch any on", "can turn any on"):
        assert absolute not in said


# A stand-in for an OpenTelemetry SDK and exporter, importable but never to be imported:
# each writes down that it was.
FAKE_SDK = {
    "fake_otel_exporter/__init__.py": "open({mark!r}, 'a').write('exporter imported\\n')\n",
    "sentry_sdk/__init__.py": "open({mark!r}, 'a').write('sentry imported\\n')\n"
                              "def init(*a, **k):\n"
                              "    open({mark!r}, 'a').write('sentry set up\\n')\n",
}

# The window, built offscreen in a process of its own, as the build's smoke test builds it;
# then what the process holds and what the programs it starts would get.
END_TO_END = """
import json, sys
import mediabrowser
from mediabrowser import no_telemetry
from mediabrowser.core import hostenv, outbound
from mediabrowser.gui.app import build_app
from mediabrowser.gui.main_window import MainWindow
app = build_app(["mediabrowser"])
window = MainWindow()
window.show()
for _ in range(20):
    app.processEvents()
loaded = sorted(name for name in sys.modules
                if name.startswith(("opentelemetry", "sentry_sdk", "fake_otel", "ddtrace")))
work, user = hostenv.host_env(), hostenv.user_env()
print(json.dumps({
    "problems": no_telemetry.problems(), "loaded": loaded, "sent": len(outbound.entries()),
    "work": {k: v for k, v in work.items() if k.startswith(("OTEL_", "SENTRY_", "DD_"))
             or k in no_telemetry.OFF or k == "NODE_OPTIONS"},
    "user": {k: v for k, v in user.items()
             if k.startswith(("OTEL_", "SENTRY_")) or k == "DO_NOT_TRACK"},
}))
window.close()
"""


def test_the_window_in_a_hostile_environment_configures_exports_and_sends_nothing(tmp_path):
    """Every switch set, and a telemetry SDK and an exporter where Python would find them:
    the window opens and works; nothing of them is imported, configured or sent; the
    programs the app starts for its own work (mpv, ffmpeg, its helpers) get every off
    switch and none of the switches; and what it opens for the user (their browser, their
    file manager) gets the user's own settings, an OTEL_ one they set included. As DA
    Vibe Manager's AppProcess test, for this app's window."""
    mark = tmp_path / "imported.txt"
    sdk = tmp_path / "site"
    for name, text in FAKE_SDK.items():
        (sdk / name).parent.mkdir(parents=True, exist_ok=True)
        (sdk / name).write_text(text.format(mark=str(mark)), encoding="utf-8")
    env = {**HOSTILE, "PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
           "LC_ALL": "C.UTF-8",
           "XDG_DATA_HOME": str(tmp_path / "data"), "XDG_CONFIG_HOME": str(tmp_path / "config"),
           "XDG_CACHE_HOME": str(tmp_path / "cache"), "QT_QPA_PLATFORM": "offscreen",
           "DBUS_SESSION_BUS_ADDRESS": "unix:path=/dev/null/no-session-bus-for-tests",
           "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring",
           "PYTHONPATH": os.pathsep.join([str(ROOT), str(sdk)])}
    out = subprocess.run([sys.executable, "-c", END_TO_END], env=env, cwd=tmp_path,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    said = json.loads(out.stdout.strip().splitlines()[-1])
    assert said["problems"] == [] and said["loaded"] == [] and said["sent"] == 0
    assert not mark.exists(), mark.read_text()
    work = said["work"]
    assert not [k for k in work if k.startswith(("SENTRY_", "DD_")) or k == "NODE_OPTIONS"]
    assert not [k for k in work if k.startswith("OTEL_") and k not in no_telemetry.OFF]
    assert _off(work) == OFF_VALUES
    user = said["user"]
    assert user["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://collector.example:4318"
    assert user["DO_NOT_TRACK"] == "0" and user["SENTRY_DSN"] == HOSTILE["SENTRY_DSN"]


# --- the programs it starts ------------------------------------------------------------


def test_the_environment_before_the_first_seal_is_kept_for_the_users_own_programs(monkeypatch):
    """seal() cleans this process's environment, which every program it starts inherits; a
    program the app only opens for the user gets theirs as it was (user_environment): the
    first seal's copy, which a later seal() doesn't replace, handed out as a copy each
    time."""
    monkeypatch.setattr(no_telemetry, "_BEFORE", None)
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://their-collector.example:4318")
    monkeypatch.setenv("DO_NOT_TRACK", "0")
    no_telemetry.seal()
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in os.environ and os.environ["DO_NOT_TRACK"] == "1"
    theirs = no_telemetry.user_environment()
    assert theirs["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://their-collector.example:4318"
    assert theirs["DO_NOT_TRACK"] == "0"
    monkeypatch.setenv("SENTRY_DSN", "https://key@sentry.example/1")
    no_telemetry.seal()                                         # again: the first copy stays
    assert "SENTRY_DSN" not in no_telemetry.user_environment()
    no_telemetry.user_environment()["MINE"] = "x"
    assert "MINE" not in no_telemetry.user_environment()


def test_what_the_app_opens_for_the_user_gets_their_environment_and_its_work_the_sealed_one(
        monkeypatch):
    """A link in the browser and a folder in the file manager (open_with_desktop, through
    xdg-open) get the user's environment (hostenv.user_env), without the AppImage's;
    mpv, ffmpeg, ffprobe and gio keep the sealed one (host_env)."""
    from mediabrowser.core import hostenv

    monkeypatch.setattr(no_telemetry, "_BEFORE", {
        **os.environ, "OTEL_EXPORTER_OTLP_ENDPOINT": "http://theirs.example", "DO_NOT_TRACK": "0",
        "APPDIR": "/tmp/.mount_x", "APPIMAGE_HOST_ENV_KEYS": "LD_LIBRARY_PATH",
        "LD_LIBRARY_PATH": "/tmp/.mount_x/usr/lib/x11"})
    user, work = hostenv.user_env(), hostenv.host_env()
    assert user["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://theirs.example"
    assert user["DO_NOT_TRACK"] == "0"
    assert "APPDIR" not in user and "LD_LIBRARY_PATH" not in user   # nothing of the AppImage's
    assert "OTEL_EXPORTER_OTLP_ENDPOINT" not in work and _off(work) == OFF_VALUES
    started = []
    monkeypatch.setattr(hostenv, "_start", lambda argv, env: started.append((argv, env)))
    monkeypatch.setattr(hostenv.shutil, "which", lambda name, path=None: f"/usr/bin/{name}")
    assert hostenv.open_with_desktop("https://example.org/") is True
    assert hostenv.open_with_desktop("file:///home/u/Videos") is True
    assert [env["OTEL_EXPORTER_OTLP_ENDPOINT"] for _argv, env in started] == \
        ["http://theirs.example"] * 2
    # Every other program the app starts is given host_env(), the sealed environment.
    for path in sorted((PACKAGE / "core").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "user_env()" not in text or path.name == "hostenv.py", path.name


def test_the_v3_verifiers_and_the_share_helpers_processes_are_given_nothing():
    """Tinfoil's V3 verifier (tinfoil_direct.py) and the helpers that look at a share
    (disk.py, library.py) are started with an empty environment, which stays empty."""
    direct = (PACKAGE / "core" / "tinfoil_direct.py").read_text(encoding="utf-8")
    assert "verify(document, nonce, folder, environment={}," in direct
    for name in ("disk.py", "library.py"):
        text = (PACKAGE / "core" / name).read_text(encoding="utf-8")
        assert text.count("env={}") >= 1, name


# --- what loads code, or reports a crash ----------------------------------------------


def test_a_distributions_crash_reporter_is_taken_off_pythons_exception_hook(monkeypatch):
    """Run on the system's Python, Ubuntu's sitecustomize makes apport's hook Python's
    sys.excepthook (Fedora's does the same with ABRT's), and whoopsie can upload what
    apport writes: problems() names it, and seal() puts Python's own back. A hook of
    anything else is left as it is."""
    apport = types.ModuleType("apport_python_hook")
    exec("def apport_excepthook(kind, value, tb):\n    pass\n", apport.__dict__)
    monkeypatch.setitem(sys.modules, "apport_python_hook", apport)
    monkeypatch.setattr(sys, "excepthook", apport.apport_excepthook)
    assert ("a distribution's crash reporter is Python's exception hook: apport_python_hook"
            in no_telemetry.problems())
    no_telemetry.seal()
    assert sys.excepthook is sys.__excepthook__ and no_telemetry.problems() == []

    def mine(kind, value, tb):
        pass
    monkeypatch.setattr(sys, "excepthook", mine)
    no_telemetry.seal()
    assert sys.excepthook is mine


def test_no_pydantic_plugin_is_loaded_or_shown_the_clients_models(tmp_path):
    """pydantic, which Privacy Mode's client validates sigstore's bundles with, loads every
    installed plugin (a "pydantic" entry point: Logfire registers one) when a model is
    built, and hands it the models. With PYDANTIC_DISABLE_PLUGINS=__all__ it loads none:
    shown with a plugin of the test's own on the path, which writes down that it was."""
    from mediabrowser.core import vendored

    pytest.importorskip("pydantic", reason="Privacy Mode's client is not installed here")
    client = vendored.location()
    if client is None:
        pytest.skip("Privacy Mode's client is not installed here")
    site = tmp_path / "site"
    (site / "fake_plugin-1.0.dist-info").mkdir(parents=True)
    (site / "fake_plugin-1.0.dist-info" / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: fake-plugin\nVersion: 1.0\n")
    (site / "fake_plugin-1.0.dist-info" / "entry_points.txt").write_text(
        "[pydantic]\nfake = fakeplugin:plugin\n")
    record = tmp_path / "loaded.txt"
    (site / "fakeplugin.py").write_text(
        f"open({str(record)!r}, 'a').write('loaded\\n')\n"
        "class Plugin:\n"
        "    def new_schema_validator(self, *a, **k):\n"
        "        return None, None, None\n"
        "plugin = Plugin()\n")
    model = ("import pydantic\n"
             "class Thing(pydantic.BaseModel):\n"
             "    x: int\n"
             "Thing(x=1)\n")
    env = {"PATH": "", "HOME": str(tmp_path),
           "PYTHON_KEYRING_BACKEND": "keyring.backends.null.Keyring", "PYTHONPATH": str(ROOT)}
    # pydantic is Privacy Mode's client's: its folder first, as the app puts it, with the
    # app's package imported (sealed) or not
    path = f"import sys; sys.path[:0] = [{client!r}]; sys.path.append({str(site)!r})\n"
    for first, loads in (("", True), ("import mediabrowser\n", False)):
        code = first + path + model
        out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                             text=True, timeout=60)
        assert out.returncode == 0, out.stderr
        assert record.exists() is loads, (first, out.stderr)
        record.unlink(missing_ok=True)


# --- what is shipped -------------------------------------------------------------------

LOCKS = sorted([*(ROOT / "packaging").glob("*.lock"),
                *(ROOT / "packaging" / "appimage").glob("*requirements.txt")])


@pytest.mark.parametrize("lock", LOCKS, ids=lambda p: p.name)
def test_no_lock_holds_a_package_that_exists_to_send_telemetry(lock):
    """Privacy Mode's client, Tinfoil's V3 verifier, what the AppImage carries and what
    builds it."""
    names = re.findall(r"^([A-Za-z0-9_.-]+)(?:\[[^\]]*\])?==", lock.read_text(encoding="utf-8"),
                       re.M)
    assert names and no_telemetry.denied(names) == []


def test_every_lock_is_checked():
    assert {p.name for p in LOCKS} == {"private-mode.lock", "tinfoil-v3.lock",
                                       "requirements.txt", "build-requirements.txt"}


def test_the_build_stops_when_the_appimage_would_carry_one(tmp_path):
    """build.sh checks what is installed in the AppImage - its Python's site-packages,
    Privacy Mode's client, Tinfoil's V3 verifier - against the same list
    (DENIED_DISTRIBUTIONS), with the commit's own copy of the module: run here on folders
    of installed packages, one of them Sentry's."""
    build = (ROOT / "packaging" / "appimage" / "build.sh").read_text(encoding="utf-8")
    start = build.index("<<'NO_TELEMETRY'")
    script = build[build.index("\n", start) + 1:build.index("\nNO_TELEMETRY\n", start)]
    assert '"$PYTHON" -I - "$REPO/mediabrowser/no_telemetry.py" "$SITE" "$PRIVATE_MODE" ' \
           '"$TINFOIL_V3" <<\'NO_TELEMETRY\'' in build
    folders = []
    for folder, names in (("site", ("PySide6_Essentials-6.11.3",)),
                          ("private-mode", ("tinfoil-0.15.0", "sentry_sdk-2.40.0")),
                          ("tinfoil-v3", ("tinfoil-0.16.1",))):
        for name in names:
            info = tmp_path / folder / f"{name}.dist-info"
            info.mkdir(parents=True)
            (info / "METADATA").write_text(
                f"Metadata-Version: 2.1\nName: {name.rsplit('-', 1)[0]}\nVersion: 1\n")
        folders.append(str(tmp_path / folder))

    def run():
        return subprocess.run([sys.executable, "-I", "-S", "-c", script, str(MODULE), *folders],
                              capture_output=True, text=True, timeout=60)

    refused = run()
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert "packages that send telemetry: sentry_sdk" in refused.stderr
    sentry = tmp_path / "private-mode" / "sentry_sdk-2.40.0.dist-info"
    (sentry / "METADATA").unlink()
    sentry.rmdir()
    passed = run()
    assert passed.returncode == 0 and "none of 3 packages" in passed.stdout, passed.stderr
