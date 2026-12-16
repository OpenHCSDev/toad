"""Textual Changes sidebar panel over the shared ``ChangesPanelView`` owner."""

from __future__ import annotations

from agent_comms.transport.request import CoreAccess
from pathlib import Path

from agent_comms.projects.checkout_changes_wire import (
    BranchDiffScope,
    CheckoutChanges,
    WorkingTreeDiffScope,
)
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.events import Show
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from toad.client.changes_panel import ChangesPanelView
from toad.widgets.sidebar_panel import VerticalSidebarPanel


class ChangesPanel(ChangesPanelView, VerticalSidebarPanel):
    """Textual right-sidebar Changes & Diff panel inheriting shared ``ChangesPanelView``."""

    def __init__(self, checkout: Path) -> None:
        super().__init__()
        self.init_changes_view(checkout)
        self._file_paths: list[str] = [""]

    def compose(self) -> ComposeResult:
        yield Static("Loading changes…", id="changes-header")
        with Horizontal(id="changes-scope-bar"):
            yield Button("Working tree", id="changes-scope-wt")
            yield Button("Branch vs main", id="changes-scope-branch")
            yield Button("↻", id="changes-refresh")
        yield OptionList(id="changes-files")
        with VerticalScroll(id="changes-diff-scroll"):
            yield Static("", id="changes-diff", markup=False)
        yield Input(placeholder="Commit message…", id="changes-commit-input")
        with Horizontal(id="changes-actions-bar"):
            yield Button("Commit", id="changes-commit")
            yield Button("Push", id="changes-push")
            yield Button("Open PR", id="changes-pr")
            yield Button("Snapshot", id="changes-snapshot")
            yield Button("Restore", id="changes-restore")
            yield Button("Remove WT", id="changes-remove-wt")
        yield Static("", id="changes-status")

    def changes_core(self) -> CoreAccess:
        return self.app.coordination_access.open_current().core

    def run_changes_work(self, coro, *, group: str, exclusive: bool = False) -> None:
        if self.is_mounted:
            self.run_worker(coro, exclusive=exclusive, group=group)

    def changes_input_text(self) -> str:
        return self.query_one("#changes-commit-input", Input).value

    def clear_changes_input(self) -> None:
        self.query_one("#changes-commit-input", Input).value = ""

    @on(Show)
    def _on_show(self) -> None:
        self.trigger_refresh()

    def show_checkout(self, path: Path) -> None:
        if self.set_checkout(path) and self.is_attached:
            self.trigger_refresh()

    @on(Button.Pressed, "#changes-scope-wt")
    def _pick_working_tree(self) -> None:
        self.pick_diff_scope(WorkingTreeDiffScope)

    @on(Button.Pressed, "#changes-scope-branch")
    def _pick_branch(self) -> None:
        self.pick_diff_scope(BranchDiffScope)

    @on(Button.Pressed, "#changes-refresh")
    def _on_refresh_pressed(self) -> None:
        self.trigger_refresh()

    @on(OptionList.OptionSelected, "#changes-files")
    def _on_file_picked(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if 0 <= idx < len(self._file_paths):
            self.pick_selected_file(self._file_paths[idx])

    @on(Button.Pressed, "#changes-commit")
    def _on_commit_pressed(self) -> None:
        self.trigger_commit()

    @on(Button.Pressed, "#changes-push")
    def _on_push_pressed(self) -> None:
        self.trigger_push()

    @on(Button.Pressed, "#changes-pr")
    def _on_pr_pressed(self) -> None:
        self.trigger_create_pr()

    @on(Button.Pressed, "#changes-snapshot")
    def _on_snapshot_pressed(self) -> None:
        self.trigger_save_snapshot()

    @on(Button.Pressed, "#changes-restore")
    def _on_restore_pressed(self) -> None:
        self.trigger_restore_latest()

    @on(Button.Pressed, "#changes-remove-wt")
    def _on_remove_wt_pressed(self) -> None:
        self.trigger_remove_worktree()

    def apply_changes_presentation(
        self,
        changes: CheckoutChanges,
        *,
        header: str,
        file_rows: tuple[tuple[str, str], ...],
        selected_row: int,
        diff_text: str,
    ) -> None:
        if not self.is_mounted:
            return
        self.query_one("#changes-header", Static).update(header)
        options = self.query_one("#changes-files", OptionList)
        options.clear_options()
        self._file_paths = [path for path, _label in file_rows]
        for _path, label in file_rows:
            options.add_option(Option(label))
        self.query_one("#changes-diff", Static).update(diff_text)

    def set_changes_status(self, message: str) -> None:
        if self.is_mounted:
            self.query_one("#changes-status", Static).update(message)
