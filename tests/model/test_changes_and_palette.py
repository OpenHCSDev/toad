"""Shared-owner tests for ChangesPanelView (Qt + TUI), CommandPaletteState/View, and ThreadModelChoiceView."""

from __future__ import annotations

import asyncio
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest
from PySide6.QtWidgets import QApplication

from agent_comms.projects.checkout_changes import execute_checkout_action, read_checkout_changes
from agent_comms.projects.checkout_changes_wire import (
    BranchDiffScope,
    WorkingTreeDiffScope,
)
from agent_comms.transport.tools.checkout_tools import (
    CommsCheckoutActionTool,
    CommsCheckoutChangesTool,
)


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    return QApplication.instance() or QApplication([])


def _init_git_repo(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=repo, check=True)
    (repo / "hello.txt").write_text("line1\n", encoding="utf-8")
    subprocess.run(["git", "add", "hello.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


class _DummyRenderer:
    def themed(self, _widget, callback) -> None:
        callback()

    def theme(self, _colour) -> str:
        return "#88c0d0"


class _ImmediatePrep:
    async def run_thread(self, work, *args):
        return work(*args)


def test_qt_changes_panel_reads_diffs_switches_scope_and_commits_via_core(
    qt_app: QApplication, tmp_path: Path
) -> None:
    from toad.client.changes_panel import ChangesPanelView
    from toad.qt.changes_panel import QtChangesPanel
    from toad.widgets.changes_panel import ChangesPanel

    assert issubclass(QtChangesPanel, ChangesPanelView)
    assert issubclass(ChangesPanel, ChangesPanelView)

    repo = tmp_path / "repo"
    _init_git_repo(repo)
    subprocess.run(["git", "checkout", "-b", "feature/panel"], cwd=repo, check=True, capture_output=True)
    (repo / "hello.txt").write_text("line1\nline2\n", encoding="utf-8")

    class FakeCore:
        def call(self, request):
            if isinstance(request, CommsCheckoutChangesTool):
                return read_checkout_changes(
                    Path(request.checkout),
                    scope=request.scope,
                    file_path=request.file_path,
                )
            if isinstance(request, CommsCheckoutActionTool):
                return execute_checkout_action(None, Path(request.checkout), request.action)  # type: ignore[arg-type]
            raise AssertionError(f"Unexpected request: {request!r}")

    core = FakeCore()
    app = SimpleNamespace(
        project_dir=SimpleNamespace(path=repo),
        renderer=_DummyRenderer(),
        preparation=_ImmediatePrep(),
        coordination_access=SimpleNamespace(
            observing=lambda _root: SimpleNamespace(core=core),
            open_current=lambda: SimpleNamespace(core=core),
        ),
    )

    async def exercise() -> None:
        panel = QtChangesPanel(app)
        try:
            await panel.load_changes(panel._core, app.preparation.run_thread)
            assert "feature/panel" in panel.header_label.text()
            assert "1 file" in panel.header_label.text()
            assert panel.file_list.count() == 2  # All changed files + hello.txt
            assert "+line2" in panel.diff_view.toPlainText()

            # Commit through shared ChangesPanelView -> refreshes working tree to clean!
            panel.commit_input.setText("Add line2")
            panel._on_commit()
            await asyncio.gather(*tuple(panel._tasks))
            assert "clean" in panel.header_label.text()
            assert "Committed" in panel.status_label.text()

            # Switch to Branch vs main -> shows committed change!
            panel._pick_scope(BranchDiffScope)
            await asyncio.gather(*tuple(panel._tasks))
            assert panel.diff_scope is BranchDiffScope
            assert "1 file" in panel.header_label.text()
            assert "+line2" in panel.diff_view.toPlainText()

            # Switch back to Working tree -> clean
            panel._pick_scope(WorkingTreeDiffScope)
            await asyncio.gather(*tuple(panel._tasks))
            assert "clean" in panel.header_label.text()
        finally:
            panel.deleteLater()

    asyncio.run(exercise())


def test_shared_command_palette_and_open_in_menu_and_model_choice_ancestor(
    qt_app: QApplication,
) -> None:
    from toad.application_actions import ApplicationCommands
    from toad.client.application_actions import (
        ApplicationAction,
        ApplicationMenuBranch,
        CommandPaletteAction,
        OpenInEditorAction,
        OpenInFilesAction,
        OpenInTerminalAction,
    )
    from toad.client.command_palette import CommandPaletteState, CommandPaletteView
    from toad.client.model_selection import ThreadModelChoiceView
    from toad.qt.command_palette import QtCommandPaletteDialog
    from toad.qt.model_selection import QtThreadModelChoiceDialog
    from toad.widgets.comms_command_dialog import ThreadModelChoiceDialog

    # Shared ancestors enforced across Qt and Textual (no parallel copies)
    assert issubclass(QtCommandPaletteDialog, CommandPaletteView)
    assert issubclass(ApplicationCommands, CommandPaletteView)
    assert issubclass(QtThreadModelChoiceDialog, ThreadModelChoiceView)
    assert issubclass(ThreadModelChoiceDialog, ThreadModelChoiceView)

    opened_dms: list[str] = []
    app = SimpleNamespace(
        settings=SimpleNamespace(ui=SimpleNamespace(message_font_scale=100, footer=True)),
        transfers_offered=lambda: (),
        renderer=_DummyRenderer(),
        open_direct_messages=opened_dms.append,
        coordination_access=SimpleNamespace(
            open_current=lambda: SimpleNamespace(
                snapshot=SimpleNamespace(threads={"pi-worker": object(), "agy-comms": object()}),
                channels={"#comms": object(), "#all": object()},
            )
        ),
    )

    # Open in ▸ submenu is auto-discovered via MenuBranch, and Command palette is top-level
    tree = ApplicationAction.menu_tree(app)
    branches = {item.title: item for item in tree if isinstance(item, ApplicationMenuBranch)}
    assert "Open in" in branches
    open_types = [type(cmd) for cmd, _ in branches["Open in"].items]
    assert open_types == [OpenInTerminalAction, OpenInEditorAction, OpenInFilesAction]
    assert any(
        not isinstance(item, ApplicationMenuBranch) and type(item[0]) is CommandPaletteAction
        for item in tree
    )

    # CommandPaletteState includes actions + threads + channels and fuzzy-ranks cleanly
    state = CommandPaletteState()
    entries = state.entries(app)
    labels = [item.label for item in entries]
    assert "@pi-worker" in labels
    assert "#comms" in labels
    assert "Terminal" in labels

    filtered = state.filter("pi-work", entries)
    assert filtered and filtered[0].label == "@pi-worker"

    # QtCommandPaletteDialog filters live and executes the chosen item
    dialog = QtCommandPaletteDialog(app, parent=None)
    try:
        dialog.search_input.setText("@pi-worker")
        assert dialog.results.count() >= 1
        dialog._activate_current()
        assert opened_dms == ["pi-worker"]
    finally:
        dialog.deleteLater()


def test_shared_message_search_and_terminal_panel_owners(
    qt_app: QApplication, tmp_path: Path
) -> None:
    from agent_comms.messaging.message_search_wire import MessageSearchHit, MessageSearchResult
    from agent_comms.transport.tools.sidebar import CommsSearchMessagesTool
    from toad.client.message_search import MessageSearchView
    from toad.client.terminal_panel import TerminalPanelView
    from toad.qt.message_search import QtMessageSearchDialog
    from toad.qt.terminal_panel import QtTerminalPanel
    from toad.screens.message_search import MessageSearchScreen
    from toad.widgets.terminal_panel import TerminalPanel

    assert issubclass(QtMessageSearchDialog, MessageSearchView)
    assert issubclass(MessageSearchScreen, MessageSearchView)
    assert issubclass(QtTerminalPanel, TerminalPanelView)
    assert issubclass(TerminalPanel, TerminalPanelView)

    opened_dms: list[str] = []

    class FakeCore:
        def call(self, request):
            assert isinstance(request, CommsSearchMessagesTool)
            return MessageSearchResult(
                query=request.query,
                target=request.target,
                hits=(
                    MessageSearchHit(
                        seq=42,
                        message_id="abc",
                        sender="pi-worker",
                        target="user",
                        timestamp="2026-12-04T16:00:00Z",
                        snippet="found the matching phrase here",
                    ),
                ),
                scanned=10,
            )

    core = FakeCore()
    app = SimpleNamespace(
        project_dir=SimpleNamespace(path=tmp_path),
        renderer=_DummyRenderer(),
        preparation=_ImmediatePrep(),
        open_direct_messages=opened_dms.append,
        coordination_access=SimpleNamespace(open_current=lambda: SimpleNamespace(core=core)),
    )

    async def exercise() -> None:
        dlg = QtMessageSearchDialog(app, parent=None)
        try:
            dlg.query_input.setText("matching phrase")
            await dlg.execute_search("matching phrase", dlg._core, app.preparation.run_thread)
            assert dlg.results.count() == 1
            assert "pi-worker" in dlg.results.item(0).text()
            dlg._open_selected()
            assert opened_dms == ["pi-worker"]
        finally:
            dlg.deleteLater()

        term = QtTerminalPanel(app)
        try:
            await term.start_shell()
            await term.send_input("echo PTY_SMOKE_OK\r")
            for _ in range(30):
                await asyncio.sleep(0.1)
                if "PTY_SMOKE_OK" in term.screen_view.toPlainText():
                    break
            assert "PTY_SMOKE_OK" in term.screen_view.toPlainText()
        finally:
            await term.close_shell()
            term.deleteLater()

    asyncio.run(exercise())
