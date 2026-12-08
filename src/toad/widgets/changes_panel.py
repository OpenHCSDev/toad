"""Textual Changes sidebar panel over the shared ``ChangesPanelView`` owner."""

from __future__ import annotations

from pathlib import Path

from agent_comms.projects.checkout_changes_wire import (
    BranchDiffScope,
    CheckoutChanges,
    WorkingTreeDiffScope,
)
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Show
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from toad.client.changes_panel import ChangesPanelView
from toad.widgets.side_bar import SidebarPanelWidget


class ChangesPanel(ChangesPanelView, SidebarPanelWidget, Vertical):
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

    def _core(self) -> object | None:
        access = self.app.coordination_access
        current = access.open_current()
        return current.core if current is not None else None

    @on(Show)
    def _on_show(self) -> None:
        self.refresh_changes()

    def show_checkout(self, path: Path) -> None:
        if self.set_checkout(path) and self.is_attached:
            self.refresh_changes()

    def refresh_changes(self) -> None:
        if not self.is_mounted:
            return
        self.run_worker(
            self.load_changes(self._core, self.app.preparation.run_thread),
            exclusive=True,
            group="changes-refresh",
        )

    @on(Button.Pressed, "#changes-scope-wt")
    def _pick_working_tree(self) -> None:
        if self.set_diff_scope(WorkingTreeDiffScope):
            self.refresh_changes()

    @on(Button.Pressed, "#changes-scope-branch")
    def _pick_branch(self) -> None:
        if self.set_diff_scope(BranchDiffScope):
            self.refresh_changes()

    @on(Button.Pressed, "#changes-refresh")
    def _on_refresh_pressed(self) -> None:
        self.refresh_changes()

    @on(OptionList.OptionSelected, "#changes-files")
    def _on_file_picked(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if 0 <= idx < len(self._file_paths) and self.set_selected_file(self._file_paths[idx]):
            self.refresh_changes()

    @on(Button.Pressed, "#changes-commit")
    def _on_commit_pressed(self) -> None:
        inp = self.query_one("#changes-commit-input", Input)
        message = inp.value.strip()
        if not message:
            self.present_changes_error("Enter a commit message first.")
            return
        inp.value = ""
        self.run_worker(
            self.execute_action(
                self._core, self.app.preparation.run_thread, self.commit_action(message)
            ),
            group="changes-action",
        )

    @on(Button.Pressed, "#changes-push")
    def _on_push_pressed(self) -> None:
        self.run_worker(
            self.execute_action(
                self._core, self.app.preparation.run_thread, self.push_action()
            ),
            group="changes-action",
        )

    @on(Button.Pressed, "#changes-pr")
    def _on_pr_pressed(self) -> None:
        title = self.query_one("#changes-commit-input", Input).value.strip()
        self.run_worker(
            self.execute_action(
                self._core, self.app.preparation.run_thread, self.create_pr_action(title=title)
            ),
            group="changes-action",
        )

    @on(Button.Pressed, "#changes-snapshot")
    def _on_snapshot_pressed(self) -> None:
        label = self.query_one("#changes-commit-input", Input).value.strip() or "Manual snapshot"
        self.run_worker(
            self.execute_action(
                self._core, self.app.preparation.run_thread, self.save_snapshot_action(label)
            ),
            group="changes-action",
        )

    @on(Button.Pressed, "#changes-restore")
    def _on_restore_pressed(self) -> None:
        changes = self.current_changes
        if changes is None or not changes.snapshots:
            self.present_changes_error("No saved snapshots for this checkout.")
            return
        self.run_worker(
            self.execute_action(
                self._core,
                self.app.preparation.run_thread,
                self.restore_snapshot_action(changes.snapshots[0].ref),
            ),
            group="changes-action",
        )

    @on(Button.Pressed, "#changes-remove-wt")
    def _on_remove_wt_pressed(self) -> None:
        self.run_worker(
            self.execute_action(
                self._core, self.app.preparation.run_thread, self.remove_worktree_action()
            ),
            group="changes-action",
        )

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

    def present_changes_error(self, message: str) -> None:
        if self.is_mounted:
            self.query_one("#changes-status", Static).update(message)

    def present_changes_notice(self, message: str) -> None:
        if self.is_mounted:
            self.query_one("#changes-status", Static).update(message)
