"""The APK's package closure: every non-stdlib top-level module the APK's start loads.

Run with the interpreter whose packages the APK bundles, from a Toad checkout:
    PYTHONPATH=src python tools/android/closure.py OUT.json
Enters the APK's environment, imports toad.qt.android and loads its client as the APK's start
does (`load_client`, after the first frame), and writes
{top-level name: {"root": path}} for assemble.py.
"""
import json
import sys
import sysconfig
from importlib.machinery import ModuleSpec
from pathlib import Path

stdlib = Path(sysconfig.get_paths()["stdlib"]).resolve()
from toad.qt.android_app import enter

enter()
before = set(sys.modules)
import toad.qt.android  # noqa: E402 - the import is the measurement

# The client loads after the first frame, through the call the APK's start makes.
toad.qt.android.load_client()
# Discover lazily-loaded Qt panel, picker, file-picker, team-board, and ACP/wire modules
# during APK packaging so all third-party dependencies are bundled without loading at cold start.
from agent_comms.ui_model.observation import ServiceResult  # noqa: E402
from toad.client.connection import DeferredObservationHandler  # noqa: E402
from toad.client.interactive_dialog import ElicitationBridge  # noqa: E402
from toad.client.session_sources import AgentFactory  # noqa: E402
from toad.core.events import ToolCallWireBackend  # noqa: E402
from toad.qt.composer import DeferredFilePickers  # noqa: E402
from toad.qt.conversation import DeferredQtSurface  # noqa: E402
from toad.qt.placement import DeferredQtPanel, DeferredSidebarPanel  # noqa: E402
from toad.qt.thread_view import DeferredModelPicker  # noqa: E402
from toad.tool_output import ExternalToolContentDecoder  # noqa: E402

DeferredQtPanel.acquire_declarations()
for _panel in (
    "thread_comms_panel",
    "plan_panel",
    "project_panel",
    "changes_panel",
    "terminal_panel",
    "context_panel",
):
    DeferredSidebarPanel.member_named(_panel)
DeferredQtSurface.acquire_declarations()
DeferredModelPicker.acquire_declarations()
DeferredFilePickers.acquire_declarations()
DeferredObservationHandler.acquire_declarations()
ServiceResult.acquire_declarations()
ToolCallWireBackend.acquire_declarations()
ExternalToolContentDecoder.acquire_declarations()
ElicitationBridge.acquire_declarations()
AgentFactory.acquire_declarations()

closure = {}
# Modules with no file of their own on disk: shiboken makes __feature__ at runtime, and
# __mp_main__ is this script under multiprocessing's alias. Their packages ship them.
made_at_runtime = []
for name, module in sorted(sys.modules.items()):
    top = name.split(".")[0]
    if top in closure or top in sys.builtin_module_names or name in before and top != "toad":
        continue
    if module is sys.modules["__main__"]:
        made_at_runtime.append(top)
        continue
    origin = getattr(module, "__file__", None)
    if origin is None:
        continue
    path = Path(origin).resolve()
    if path.is_relative_to(stdlib) and "site-packages" not in path.parts:
        continue
    root_module = sys.modules.get(top)
    root_file = getattr(root_module, "__file__", None)
    if root_file is None:
        # Namespace packages have no __file__; their search location owns the source.
        # This closure's one-root format requires one location, just as for file packages.
        match root_module.__spec__:
            case ModuleSpec(submodule_search_locations=locations) if locations is not None:
                directory, = locations
                root = Path(directory).resolve()
            case _:
                continue
    else:
        root = Path(root_file).resolve()
    if not root.exists():
        made_at_runtime.append(top)
        continue
    closure[top] = {"root": str(root.parent if root.name == "__init__.py" else root)}

Path(sys.argv[1]).write_text(json.dumps(closure, indent=1))
print(len(closure), "packages:", " ".join(closure))
print("made at runtime, not shipped:", " ".join(sorted(set(made_at_runtime))))
