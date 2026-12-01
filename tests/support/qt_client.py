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
    """Run one walk (tests/support/qt_walks/NAME.py) in its own process against this workspace's wire;
    what it printed. A walk that raises fails the test with everything it said."""
    out = workspace.roots.attempt / f"walk-{name}"
    environment = os.environ | {
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": os.pathsep.join((str(REPOSITORY / "src"), str(REPOSITORY))),
        "XDG_CONFIG_HOME": str(out / "config"), "XDG_STATE_HOME": str(out / "state"),
    }
    environment.pop("DISPLAY", None)
    for variable in ("XDG_CONFIG_HOME", "XDG_STATE_HOME"):
        Path(environment[variable]).mkdir(parents=True)
    done = subprocess.run(
        [sys.executable, "-W", "ignore", str(WALKS / f"{name}.py"), name, str(out),
         "--comms-root", str(workspace.comms.root)],
        cwd=REPOSITORY, env=environment, capture_output=True, text=True, timeout=seconds)
    said = done.stdout + done.stderr
    assert done.returncode == 0, said
    return said
