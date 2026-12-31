"""Run the Qt app from the shipped bundle alone, against a scratch bus, through every view kind.

    python tools/android/shipped_run.py RUNTIME APP SITE_PACKAGES

bundle_check reads the shipped app's imports without running it, so it cannot see an import
the app makes at run time by name (2026-11-18: the keymap's package walk imported toad.cli
and the phone's DM view died on `No module named 'click'`). This runs it. Exit 0 when the
`shipped` qt_drive scenario passes; non-zero, with the failure, otherwise.

- The app runs on an interpreter with no site-packages, at the APK's optimization level: APP (assembled by assemble.py) and the
  recipe-built packages from SITE_PACKAGES only, entered as the APK enters (android_app.enter),
  from a copy of APP in a scratch folder, since the app keeps its state beside its folder.
- The bus is a scratch one: a fresh root seeded with a CLI thread, a peer, a direct message
  and a `#comms` channel message, served by RUNTIME's connector on a loopback port with a
  throwaway TLS front (the client speaks only HTTPS) and a scratch UI grant. HOME points at
  the scratch folder for the connector, so no live grant or bus is read or written.
- The app starts with `ui.theme` saved as a scheme Qt does not offer (`ansi-dark`, drawn in the
  terminal's own colours, which Qt has no terminal to ask): the shared toad.json can hold the
  TUI's choice, and a phone that saved one died at every launch (2026-11-18). It must open with
  the not-offered warning, and the scenario then applies every scheme Qt offers in turn.
- Then qt_drive's `frame_work` scenario counts, on the same bus, the Python functions a frame
  enters under each function Qt calls, and fails on an owner over tools/frame_work_baseline.json
  (FRAME_WORK_REBASE=1 in the environment writes the baseline instead).
- The scenario opens the welcome, every menu action that changes nothing (settings and each
  of its pages, the keymap, the transfer dialogs, channels, direct messages, the bus switcher,
  team), the channel, the CLI thread with its session details, and presses every bound action
  key on each; any exception, an error file or a ModuleNotFoundError anywhere fails the run.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path


HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parent.parent
THREAD, PEER, CHANNEL = "scratch-live-pipeline", "scratch-peer", "comms"
# Drawn in the terminal's own colours: the TUI offers it, Qt does not.
UNOFFERED_THEME = "ansi-dark"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def run(*command: str | Path, **options) -> subprocess.CompletedProcess:
    done = subprocess.run([str(word) for word in command], capture_output=True, text=True,
                          timeout=180, check=False, **options)
    if done.returncode:
        raise RuntimeError(f"{' '.join(str(word) for word in command)} failed:\n{done.stdout}{done.stderr}")
    return done


def link_or_copy(source: str, target: str) -> None:
    try:
        os.link(source, target)
    except OSError:
        shutil.copy2(source, target)


class ScratchBus:
    """A seeded bus root served over loopback TLS, and a UI profile granted to it."""

    marker = ".scratch-bus"
    """Written into every root this makes, so a drive that presses keys in open conversations
    can tell a scratch bus from a real one (`made`)."""

    def __init__(self, runtime: Path, work: Path) -> None:
        self.runtime, self.work = runtime, work
        self.root, self.home = work / "root", work / "home"
        self.processes: list[subprocess.Popen] = []

    @classmethod
    def made(cls, root: Path) -> bool:
        """Whether ``root`` is a bus this made: its marker is there."""
        return (root / cls.marker).is_file()

    def seed(self) -> None:
        # A remote UI can only read the user that the local Core already knows.
        run(self.runtime / "bin" / "python", HERE / "seed_bus.py", self.root, self.work,
            env=os.environ | {"HOME": str(self.home)})
        (self.root / self.marker).write_text("made by tools/android/shipped_run.ScratchBus\n")
        cli = self.runtime / "bin" / "agent-comms"
        for name in (THREAD, PEER):
            run(cli, "--root", self.root, "register", "--name", name, "--worktree", self.work,
                "--tags", CHANNEL, "--execution", "external", cwd=self.work)
        for target, body in ((THREAD, "a direct message"), (f"#{CHANNEL}", "a channel message")):
            run(cli, "--root", self.root, "send", "--from", PEER, "--to", target,
                "--type", "info", "--body", body, cwd=self.work)

    def serve(self) -> Path:
        cert, key = self.work / "cert.pem", self.work / "key.pem"
        run("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
            "-days", "1", "-subj", "/CN=localhost", "-addext", "subjectAltName=DNS:localhost,IP:127.0.0.1")
        port, front = free_port(), free_port()
        notify = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        notify.bind(str(self.work / "notify.sock"))
        notify.settimeout(60)
        env = os.environ | {"HOME": str(self.home), "NOTIFY_SOCKET": str(self.work / "notify.sock")}
        self.processes.append(subprocess.Popen(
            [str(self.runtime / "bin" / "agent-comms-connector"), "serve", "--root", str(self.root),
             "--port", str(port), "--issuer", f"https://localhost:{front}"],
            env=env, stdout=open(self.work / "connector.log", "w"), stderr=subprocess.STDOUT))
        if b"READY=1" not in notify.recv(4096):
            raise RuntimeError("the scratch connector did not report ready")
        notify.close()
        tls = subprocess.Popen([sys.executable, str(HERE / "tls_front.py"), str(cert), str(key), str(front), str(port)],
                               stdout=subprocess.PIPE, text=True)
        self.processes.append(tls)
        if tls.stdout.readline().strip() != "ready":
            raise RuntimeError("the TLS front did not start")
        profile = self.work / "profile.json"
        run(self.runtime / "bin" / "agent-comms-connector", "grant-ui", "--root", self.root,
            "--endpoint", f"https://localhost:{front}/mcp", "--profile", profile, "--access", "ui_access",
            env={**env, "HOME": str(self.home)})
        return profile

    def stop(self) -> None:
        for process in self.processes:
            process.terminate()
        for process in self.processes:
            try:
                process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                process.kill()


def _opt_level() -> int:
    from release_ops.android.recipe_built import python_optimize_level
    return python_optimize_level()


def shipped_qt(app: Path, recipes: Path, trust: Path, profile: Path, out: Path,
               scenario: str = "shipped") -> subprocess.CompletedProcess:
    """A qt_drive scenario (`shipped`, unless named) on the shipped interpreter: no
    site-packages, the APK's entry, the scratch bus's certificate trusted beside the bundle's
    own CA file."""
    code = (
        "import os, runpy, sys\n"
        f"sys.path[:0] = [{str(app)!r}, {str(recipes)!r}]\n"
        "from pyqt_reactive.android import enter_apk_environment as enter\n"
        "enter()\n"
        f"os.environ['SSL_CERT_FILE'] = {str(trust)!r}\n"
        "os.environ['QT_QPA_PLATFORM'] = 'offscreen'\n"
        f"sys.argv = ['qt_drive.py', {scenario!r}, {str(out)!r}, '--comms-profile', {str(profile)!r}]\n"
        f"runpy.run_path({str(CHECKOUT / 'tools' / 'qt_drive.py')!r}, run_name='__main__')\n"
    )
    # -B: the app folder ships the bytecode assemble.py compiled; this run writes none beside it.
    # It runs at the APK's optimization level, so it loads that bytecode, as the phone does.
    # The phone's workers are forks of the app (QT_DRIVE_PHONE_WORKERS): this run renders and
    # reads through them, with only the modules the APK ships.
    return subprocess.run([sys.executable, "-S", "-B", "-c", code], capture_output=True, text=True,
                          timeout=600, cwd=recipes, check=False,
                          env=os.environ | {"PYTHONOPTIMIZE": str(_opt_level()),
                                            "QT_DRIVE_PHONE_WORKERS": "1"})


def shipped_fault(app: Path, recipes: Path, crash: bool) -> subprocess.CompletedProcess:
    """The shipped interpreter's fault trace (toad.fatal_trace): Android's entry opens it first
    thing, so a native crash leaves every thread's stack under the state's errors folder.
    `crash` faults the process on purpose; otherwise it exits cleanly, which leaves no file."""
    code = (
        "import faulthandler, sys\n"
        f"sys.path[:0] = [{str(app)!r}, {str(recipes)!r}]\n"
        "from pyqt_reactive.android import enter_apk_environment as enter\n"
        "enter()\n"
        "import toad.qt.android, toad.qt.main\n"
        "from toad.fatal_trace import FatalTrace\n"
        "missing = [entry.__name__ for entry in (toad.qt.android, toad.qt.main) if 'FatalTrace' not in entry.main.__code__.co_names]\n"
        "missing and sys.exit(f'error: entries that do not open the fault trace: {missing}')\n"
        "FatalTrace.enabled()\n"
        + ("faulthandler._sigsegv()\n" if crash else "")
    )
    return subprocess.run([sys.executable, "-S", "-B", "-c", code], capture_output=True, text=True,
                          timeout=120, cwd=recipes, check=False,
                          env=os.environ | {"PYTHONOPTIMIZE": str(_opt_level()), "QT_QPA_PLATFORM": "offscreen"})


def fault_trace_failure(state: Path, app: Path, recipes: Path) -> str | None:
    """Why the fault trace would not catch a native crash on the phone, or None."""
    clean = shipped_fault(app, recipes, crash=False)
    left = sorted(state.rglob("errors/fatal*.txt"))
    if clean.returncode != 0 or left:
        return f"a clean run exited {clean.returncode} and left {[path.name for path in left]}: {clean.stderr[-2000:]}"
    crashed = shipped_fault(app, recipes, crash=True)
    traces = sorted(state.rglob("errors/fatal*.txt"))
    text = traces[-1].read_text() if traces else ""
    if crashed.returncode != -11 or "Segmentation fault" not in text or "Current thread" not in text:
        return (f"a faulted run exited {crashed.returncode} with {len(traces)} trace file(s): "
                f"{text[-1000:] or crashed.stderr[-2000:]}")
    for trace in traces:
        trace.unlink()
    return None


def main(runtime: Path, app: Path, site_packages: Path) -> int:
    from release_ops.android.recipe_built import COMPILED_RECIPE_DISTRIBUTIONS, query_runtime_environment_facts, recipe_import_names
    from release_ops.android.spec import discover_android_project_spec
    work = Path(tempfile.mkdtemp(prefix="toad-shipped-", dir=app.parent))
    bus = ScratchBus(runtime, work)
    try:
        bus.seed()
        profile = bus.serve()
        shipped = work / "kept" / "app"
        shutil.copytree(app, shipped, copy_function=link_or_copy,
                        ignore=shutil.ignore_patterns(".buildozer", "bin", "*.apk", "build.log"))
        recipes = work / "recipes"
        recipes.mkdir()
        facts = query_runtime_environment_facts(runtime / "bin" / "python")
        spec = discover_android_project_spec(CHECKOUT)
        reqs = spec.buildozer_requirements(
            frozenset(imp for imp, _ in COMPILED_RECIPE_DISTRIBUTIONS) | frozenset(facts.dist_versions),
            facts.dist_versions,
        )
        for name in sorted(recipe_import_names(reqs)):
            for candidate in site_packages.glob(f"{name}*"):
                if not (recipes / candidate.name).exists():
                    (recipes / candidate.name).symlink_to(candidate)
        # qt_drive keeps its settings and state under its OUTDIR (`out/config`, `out/state`)
        # whatever the environment holds, so the saved theme and the error files live there.
        out = work / "out"
        settings = out / "config" / "toad" / "toad.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({"ui": {"theme": UNOFFERED_THEME}}))
        trust = work / "trust.pem"
        trust.write_text((app / "cacert.pem").read_text() + (work / "cert.pem").read_text())
        result = shipped_qt(shipped, recipes, trust, profile, out)
        print(result.stdout[-6000:])
        errors = sorted((out / "state").rglob("errors/*.txt"))
        failed = (result.returncode != 0 or "ModuleNotFoundError" in result.stdout + result.stderr or errors)
        if failed:
            print(result.stderr[-8000:], file=sys.stderr)
            for error in errors:
                print(f"== {error.name}\n{error.read_text()[-3000:]}", file=sys.stderr)
            print(f"error: the shipped app failed on a scratch bus (exit {result.returncode}, "
                  f"{len(errors)} error file(s)); TOAD_SHIPPED_KEEP=1 keeps its scratch folder", file=sys.stderr)
            return 1
        print("shipped app ran every view kind and bound key on a scratch bus")
        # The deliberate crash runs the app directly (shipped_fault), not through qt_drive, so its
        # trace is under the kept state, not qt_drive's OUTDIR.
        fault = fault_trace_failure(work / "kept" / "state", shipped, recipes)
        if fault:
            print(f"error: the shipped app's fault trace: {fault}", file=sys.stderr)
            return 1
        print("a native crash in the shipped app leaves every thread's stack under its errors folder")
        # What a frame does, counted on the same bus (qt_drive's `frame_work`): the same rows
        # and views every time, so an owner's count moves only when its code does.
        counted = shipped_qt(shipped, recipes, trust, profile, work / "frame-work", scenario="frame_work")
        at = counted.stdout.find("frame work:")
        print((counted.stdout[at:] if at >= 0 else counted.stdout)[-4000:])
        if counted.returncode != 0:
            print(counted.stderr[-4000:], file=sys.stderr)
            print(f"error: a frame of the shipped app does more than tools/frame_work_baseline.json allows, "
                  f"or the count did not run (exit {counted.returncode})", file=sys.stderr)
            return 1
        return 0
    finally:
        bus.stop()
        if not os.environ.get("TOAD_SHIPPED_KEEP"):
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2]).resolve(), Path(sys.argv[3])))
