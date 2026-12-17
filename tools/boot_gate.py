"""Permanent pre-merge boot & MRO runtime gate for OpenHCSDev/toad.

Catches runtime regressions that static/import checks miss:
  1. MRO stub-shadowing (e.g. a docstring-only/pass stub sitting ahead of a concrete
     implementation in a class's C3 MRO, like #2692's WorkspaceFrame regression).
  2. Dropped `__init__` state initialization on collapsed mixins (like #2640's
     OperationalSessionPresentation.state regression).
  3. Real headless Textual `ToadApp` boot + layout + `WorkspaceScreen` restore with
     zero failed workers and non-empty SVG render.
  4. Real offscreen Qt surface instantiation + layout (`QtToadApp` concrete MRO,
     `QtKeymapScreen`, `QtChangesPanel`, `QtContextExplorer`).

Run from the repository root with the installed runtime Python:
  QT_QPA_PLATFORM=offscreen PYTHONPATH=src /home/ts/.local/share/agent-comms/current/bin/python tools/boot_gate.py < /dev/null | cat
"""

from __future__ import annotations

import asyncio
import dis
import inspect
import os
import sys
from abc import abstractmethod
from functools import singledispatch
from pathlib import Path

from agent_comms.messaging.display_references import ProjectReferences
from agent_comms.projects.checkouts import Checkout
from metaclass_registry.declared_family import DeclaredFamily
from PySide6.QtCore import QObject
from PySide6.QtWidgets import QApplication, QBoxLayout, QSizePolicy, QVBoxLayout, QWidget
from pyqt_reactive.services.publication_delivery import QtDeliveryReceiver
from textual.worker import WorkerState
from ui_theme.clock import AnimationClock

from toad.answer import Answer, Ask
from toad.app import ToadApp
from toad.cli import get_agent_binding
from toad.client.input_attention import InputAttention
from toad.client.interactive_dialog import DialogOption, DialogSpec, SingleSelectDialogField, TextDialogField
from toad.client.local_connection import LocalCoreConnection
from toad.keymap import Keymap
from toad.markdown_links import LinkContext
from toad.qt.changes_panel import QtChangesPanel
from toad.qt.comms_server_browser import QtCommsServerWindow
from toad.qt.context_panel import QtContextExplorer
from toad.qt.conversation import QtConversation
from toad.qt.interactive_dialog import QtInteractiveDialog
from toad.qt.keymap_screen import QtKeymapScreen
from toad.qt.lines import QtLineRenderer
from toad.qt.menu import QtMenu
from toad.qt.question import QtQuestion
from toad.qt.goal import QtGoalBar
from agent_comms.registry.thread_identity import RecordedThreadIncarnation
from agent_comms.planning.goals import ActiveGoal, Goal
from toad.qt.theme import offered_schemes
from toad.qt.window import QtToadApp
from toad.forms.object_configuration import ObjectGroupView
from toad.screens.settings import SettingsScreen
from toad.screens.workspace import WorkspaceFrame as TextualWorkspaceFrame
from toad.session_presentation import OperationalSessionPresentation, SessionViewState
from toad.settings_schema import ToadSettings
from toad.widgets.conversation import Conversation

REPO_ROOT = Path(__file__).resolve().parent.parent
_EMPTY_STUB_OPS = [("RESUME", 0), ("LOAD_CONST", None), ("RETURN_VALUE", None)]


@singledispatch
def _property_getter(_member: object) -> object:
    return None


@_property_getter.register(property)
def _property_fget(member: property) -> object:
    return member.fget


def _is_empty_stub_function(fn: object) -> bool:
    """True when `fn` is a non-abstract Python function whose bytecode is only `return None`."""
    if not inspect.isfunction(fn) or getattr(fn, "__isabstractmethod__", False):
        return False
    return [(ins.opname, ins.argval) for ins in dis.get_instructions(fn)] == _EMPTY_STUB_OPS


class _OffscreenBootHost(QWidget):
    """Minimal QWidget parent supplying renderer, settings, menu, keymap, and project_dir."""

    def __init__(self, renderer: QtLineRenderer, settings: ToadSettings) -> None:
        super().__init__()
        self.renderer = renderer
        self.settings = settings
        self.keymap = Keymap()
        self.project_dir = Checkout(REPO_ROOT)
        self.preparation = self
        self._menu = QtMenu(self, renderer, AnimationClock(lambda _ms, _fn: None))

    def run_operation(self, *_args: object, **_kwargs: object) -> None:
        pass

    def run_thread(self, *_args: object, **_kwargs: object) -> None:
        pass


class BootCheck(DeclaredFamily, affix="Check"):
    """One runtime gate check; every subclass runs in declaration order."""

    @abstractmethod
    def run(self) -> str:
        """Execute this check and return a one-line receipt; raise AssertionError on failure."""


class MroConcreteCheck(BootCheck):
    """Verify key Textual/Qt application & view classes resolve critical members concretely
    and have no empty concrete stub shadowing a real base implementation."""

    def run(self) -> str:
        for cls, attr in (
            (TextualWorkspaceFrame, "history_windows"),
            (TextualWorkspaceFrame, "is_current"),
            (TextualWorkspaceFrame, "is_active"),
            (QtToadApp, "history_windows"),
            (QtConversation, "is_current_session"),
            (Conversation, "is_current_session"),
        ):
            owner = next((c for c in cls.__mro__ if attr in c.__dict__), None)
            assert owner is not None, f"{cls.__qualname__}.{attr} missing from MRO"
            raw = owner.__dict__[attr]
            fn = _property_getter(raw) or raw
            assert not getattr(fn, "__isabstractmethod__", False), (
                f"{cls.__qualname__}.{attr} resolves to abstract stub on {owner.__qualname__}"
            )
            assert not _is_empty_stub_function(fn), (
                f"{cls.__qualname__}.{attr} resolves to empty stub on {owner.__qualname__}"
            )

        shadows: list[str] = []
        bad_delivery_mro: list[str] = []
        checked = 0
        for mod_name, mod in list(sys.modules.items()):
            if not mod_name.startswith("toad."):
                continue
            for obj in vars(mod).values():
                if not inspect.isclass(obj) or obj.__module__ != mod_name:
                    continue
                checked += 1
                mro = obj.__mro__
                if QtDeliveryReceiver in mro and QObject in mro:
                    idx_recv = mro.index(QtDeliveryReceiver)
                    idx_qt = min(
                        i for i, b in enumerate(mro)
                        if issubclass(b, QObject) and b.__module__.startswith("PySide6.")
                    )
                    if idx_qt < idx_recv:
                        bad_delivery_mro.append(
                            f"{obj.__module__}.{obj.__qualname__}: "
                            f"{mro[idx_qt].__name__} precedes QtDeliveryReceiver"
                        )
                for idx, base in enumerate(mro[1:-1], start=1):
                    if not base.__module__.startswith("toad."):
                        continue
                    for name, member in base.__dict__.items():
                        if name.startswith("_"):
                            continue
                        getter = _property_getter(member)
                        if not _is_empty_stub_function(getter):
                            continue
                        for later in mro[idx + 1 :]:
                            if name in later.__dict__:
                                later_getter = _property_getter(later.__dict__[name])
                                if later_getter is not None and not _is_empty_stub_function(later_getter):
                                    shadows.append(
                                        f"{obj.__module__}.{obj.__qualname__}.{name}: "
                                        f"empty stub on {base.__qualname__} shadows {later.__qualname__}"
                                    )
                                    break
        assert not shadows, "MRO stub-shadowing detected:\n  " + "\n  ".join(shadows)
        assert not bad_delivery_mro, (
            "QtDeliveryReceiver must precede PySide6 QObject in MRO:\n  "
            + "\n  ".join(bad_delivery_mro)
        )
        return f"MRO_CONCRETE_OK: checked={checked} classes, 0 property stub shadows"


class SessionPresentationInitCheck(BootCheck):
    """Verify OperationalSessionPresentation initializes its state and sources cleanly."""

    def run(self) -> str:
        pres = OperationalSessionPresentation()
        assert isinstance(pres.state, SessionViewState), (
            f"OperationalSessionPresentation.state expected SessionViewState, got {type(pres.state)}"
        )
        assert pres.transcript is not None
        assert pres.sources is not None
        return "SESSION_PRESENTATION_INIT_OK: state=SessionViewState"


class HeadlessTuiBootCheck(BootCheck):
    """Boot real ToadApp headlessly, restore workspace, render SVG, and verify 0 worker errors."""

    def run(self) -> str:
        async def _boot() -> str:
            project = Checkout(REPO_ROOT).resolved(strict=True)
            bus_root = Path.home() / ".agent-comms"
            conn = LocalCoreConnection(bus_root)
            binding = await get_agent_binding(conn, "")
            app = ToadApp(agent_binding=binding, project_dir=project, connection=conn)
            async with app.run_test(size=(120, 40)) as pilot:
                for _ in range(100):
                    await pilot.pause(0.25)
                    if app.current_mode == "workspace":
                        break
                await pilot.pause(0.5)
                assert app.current_mode == "workspace", (
                    f"Expected workspace mode after boot, got {app.current_mode!r} "
                    f"({type(app.screen).__name__}); workers="
                    f"{[(w.name, w.state.name, repr(w.error)) for w in app.workers]}"
                )
                scr = app.screen
                hw = list(scr.history_windows)  # type: ignore[attr-defined]
                is_cur = scr.is_current
                is_act = scr.is_active
                assert is_cur is True or is_cur is False, f"is_current must be bool, got {is_cur!r}"
                assert is_act is True or is_act is False, f"is_active must be bool, got {is_act!r}"
                svg = app.export_screenshot()
                assert len(svg) > 1000, f"rendered SVG unexpectedly tiny: {len(svg)} bytes"
                settings_screen = SettingsScreen()
                await app.push_screen(settings_screen)
                await pilot.pause(0.3)
                groups = list(settings_screen.query(ObjectGroupView))
                assert groups and all(g.parts for g in groups), (
                    f"SettingsScreen ObjectGroupView.parts missing: {groups!r}"
                )
                await app.pop_screen()
                await pilot.pause(0.1)
                worker_errors = [
                    f"{w.name}: {w.error!r}"
                    for w in app.workers
                    if w.state is WorkerState.ERROR
                ]
                assert not worker_errors, "Unhandled TUI worker errors:\n  " + "\n  ".join(worker_errors)
                return (
                    f"HEADLESS_TUI_BOOT_OK: screen={type(scr).__name__} "
                    f"history_windows={len(hw)} is_current={is_cur} is_active={is_act} "
                    f"settings_groups={len(groups)} svg_bytes={len(svg)} worker_errors=0"
                )

        return asyncio.run(_boot())


class OffscreenQtSurfaceCheck(BootCheck):
    """Instantiate real Qt dialogs/panels offscreen at phone width and verify layout."""

    def run(self) -> str:
        async def _check() -> str:
            qt_app = QApplication.instance() or QApplication([])
            settings = ToadSettings()
            scheme = next(iter(offered_schemes(os.environ).values()))
            renderer = QtLineRenderer(
                scheme,
                LinkContext(REPO_ROOT, ProjectReferences()),
                settings.diff,
                settings.ui.list_chrome,
                settings.ui.overlays,
                settings.ui.sidebar_chrome,
            )
            host = _OffscreenBootHost(renderer, settings)
            km = QtKeymapScreen(host, frozenset())
            km.resize(412, 700)
            km.show()
            km.focus_filter.setChecked(False)
            qt_app.processEvents()
            assert km.styleSheet(), "QtKeymapScreen failed to paint window stylesheet"
            assert km.width() == 412 and km.keys.width() >= 250, f"QtKeymapScreen keys cramped: {km.keys.width()}"
            assert km.table.columnWidth(0) >= 120, f"QtKeymapScreen Action column crushed: {km.table.columnWidth(0)}"

            ch = QtChangesPanel(host)
            ch.resize(360, 700)
            ch.show()
            cx = QtContextExplorer(host, {})
            cx.resize(360, 700)
            cx.show()
            qt_app.processEvents()
            assert ch.width() == 360 and ch.file_list.width() > 0
            assert cx.width() == 360 and cx._tree.width() > 0

            class _NoopAttention(InputAttention):
                def deliver(self, *args, **kwargs):
                    pass
                def publish_title(self, *args, **kwargs):
                    pass

            class _NoopKeys:
                def bind_family(self, *args, **kwargs):
                    return []

            host.input_attention = _NoopAttention(host)
            host.action_keys = _NoopKeys()

            q_box = QWidget()
            q_lay = QVBoxLayout(q_box)
            q_lay.setContentsMargins(0, 0, 0, 0)
            q = QtQuestion(host, q_box)
            q_lay.addWidget(q)
            q.update(
                Ask(
                    question="Allow running command?",
                    options=[
                        Answer("Allow once", "allow_once"),
                        Answer("Always allow this command", "allow_always"),
                        Answer("Reject", "reject"),
                        Answer("Reject and explain", "reject_explain"),
                    ],
                )
            )
            q_box.resize(412, 240)
            q_box.show()
            qt_app.processEvents()
            assert q.width() <= 412, f"QtQuestion overflowed 412px phone width: {q.width()}px"
            assert q._options_row.direction() == QBoxLayout.Direction.TopToBottom

            dlg = QtInteractiveDialog(host)
            dlg.open_dialog(
                DialogSpec(
                    title="Configure",
                    message="Phone check.",
                    fields=(
                        TextDialogField(name="n", title="Name", default="a"),
                        SingleSelectDialogField(
                            name="m",
                            title="Mode",
                            options=(DialogOption("Active", "a"), DialogOption("Standby", "s")),
                            default="a",
                        ),
                    ),
                )
            )
            dlg.resize(412, 620)
            dlg.show()
            qt_app.processEvents()
            assert dlg._title.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Fixed
            assert "QScrollBar" in dlg.styleSheet() and "QRadioButton::indicator" in dlg.styleSheet()

            bar = QtGoalBar(
                host,
                renderer,
                RecordedThreadIncarnation(name="boot-gate", created_at=1.0),
                root=str(REPO_ROOT),
            )
            bar.goal_display = Goal(
                id="boot-gate-goal",
                published_seq=1,
                text="Verify goal bar header stays fixed height and scrollbar is themed.",
                state=ActiveGoal(),
                progress="progress " * 20,
                revision=1,
            )
            bar.resize(412, 220)
            bar.show()
            qt_app.processEvents()
            assert bar.header.sizePolicy().verticalPolicy() == QSizePolicy.Policy.Fixed
            assert "QScrollBar" in bar.styleSheet()
            bar.close()

            srv = QtCommsServerWindow(REPO_ROOT, parent=host)
            srv.resize(412, 680)
            srv.show()
            qt_app.processEvents()
            assert srv.browser.server_tree.horizontalScrollBar().maximum() == 0
            assert "QScrollBar" in srv.browser.server_tree.verticalScrollBar().styleSheet()
            srv.close()

            dlg.close()
            q_box.close()
            km.close()
            ch.close()
            cx.close()
            host.close()
            for task in asyncio.all_tasks():
                if task is not asyncio.current_task():
                    task.cancel()
            return (
                f"OFFSCREEN_QT_SURFACE_OK: keymap={km.width()}x{km.height()} "
                f"changes={ch.width()}x{ch.height()} context={cx.width()}x{cx.height()} "
                f"question={q.width()}x{q.height()} dialog={dlg.width()}x{dlg.height()}"
            )

        return asyncio.run(_check())


def main() -> int:
    for check_cls in BootCheck.members_with(BootCheck):
        receipt = check_cls().run()
        print(receipt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
