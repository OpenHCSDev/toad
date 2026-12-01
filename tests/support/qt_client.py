"""The real Qt client on a test's own bus: a walk opens it as the app does and reads what it draws."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from support.workspace import Workspace

REPOSITORY = Path(__file__).resolve().parents[2]
WALKS = Path(__file__).parent / "qt_walks"


def walk(workspace: Workspace, name: str, *, seconds: float = 120) -> str:
    """Run one walk (tests/support/qt_walks/NAME.py) against this workspace's wire; what it printed."""
    return run(workspace, WALKS / f"{name}.py", name, seconds=seconds)


def drive(workspace: Workspace, scenario: str, *, seconds: float = 120, **variables: str) -> str:
    """Run one of tools/qt_drive.py's scenarios against this workspace's wire; what it printed."""
    return run(workspace, REPOSITORY / "tools" / "qt_drive.py", scenario, seconds=seconds, **variables)


def run(workspace: Workspace, script: Path, scenario: str, *, seconds: float, **variables: str) -> str:
    """Run a scenario of the real client in its own process. One that raises fails the test with
    everything it said."""
    import json as _json

    out = workspace.roots.attempt / f"walk-{scenario}"
    home = out / "home"
    cache = home / ".cache"
    environment = os.environ | {
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join((str(REPOSITORY / "src"), str(REPOSITORY))),
        "XDG_CONFIG_HOME": str(out / "config"), "XDG_STATE_HOME": str(out / "state"),
        "XDG_CACHE_HOME": str(cache),
        "HOME": str(home),
        "COMMS_ROOT": str(workspace.comms.root),
    } | variables
    environment.pop("DISPLAY", None)
    for variable in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        Path(environment[variable]).mkdir(parents=True)
    home.mkdir(parents=True, exist_ok=True)
    greys = [f"#{level:02x}{level:02x}{level:02x}" for level in range(0x10, 0x100, 0x10)]
    palette = {f"color{index}": greys[index % len(greys)] for index in range(16)}
    wal_data = _json.dumps({"wallpaper": "", "alpha": "100",
        "special": {"background": "#101010", "foreground": "#e0e0e0", "cursor": "#e0e0e0"},
        "colors": palette})
    wal_dirs = [cache / "wal", home / ".cache" / "wal"]
    if "XDG_CACHE_HOME" in os.environ:
        wal_dirs.append(Path(os.environ["XDG_CACHE_HOME"]) / "wal")
    for wal_dir in wal_dirs:
        wal_dir.mkdir(parents=True, exist_ok=True)
        (wal_dir / "colors.json").write_text(wal_data)
    done = subprocess.run(
        [sys.executable, "-W", "ignore", str(script), scenario, str(out),
         "--comms-root", str(workspace.comms.root)],
        cwd=REPOSITORY, env=environment, capture_output=True, text=True, timeout=seconds)
    said = done.stdout + done.stderr
    assert done.returncode == 0, said
    return said
