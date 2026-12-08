"""Toolkit-neutral owner for the thread/DM Changes panel (live git status, diffs, and actions).

Both Qt's ``QtChangesPanel`` and Textual's ``ChangesPanel`` inherit ``ChangesPanelView``
so scope selection, file row formatting, Core RPC requests (``CommsCheckoutChangesTool``,
``CommsCheckoutActionTool``), and commit/push/PR execution live in one shared place.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from agent_comms.projects.checkout_changes_wire import (
    BranchDiffScope,
    CheckoutAction,
    CheckoutActionResult,
    CheckoutChanges,
    CheckoutFileChange,
    CommitCheckoutAction,
    CreatePullRequestCheckoutAction,
    DiffScope,
    PushCheckoutAction,
    RemoveWorktreeCheckoutAction,
    RestoreSnapshotCheckoutAction,
    SaveSnapshotCheckoutAction,
    WorkingTreeDiffScope,
)
from agent_comms.transport.tools.checkout_tools import (
    CommsCheckoutActionTool,
    CommsCheckoutChangesTool,
)


class ChangesPanelView:
    """Shared state and Core RPC boundary for a checkout Changes & Diff panel."""

    DIFF_SCOPES: tuple[type[DiffScope], ...] = (WorkingTreeDiffScope, BranchDiffScope)

    def init_changes_view(self, checkout: Path) -> None:
        self._checkout: Path = Path(checkout)
        self._scope: type[DiffScope] = WorkingTreeDiffScope
        self._selected_path: str = ""
        self._changes: CheckoutChanges | None = None
        self._loading: bool = False

    @property
    def checkout_path(self) -> Path:
        return self._checkout

    @property
    def diff_scope(self) -> type[DiffScope]:
        return self._scope

    @property
    def selected_file(self) -> str:
        return self._selected_path

    @property
    def current_changes(self) -> CheckoutChanges | None:
        return self._changes

    def set_checkout(self, checkout: Path) -> bool:
        resolved = Path(checkout)
        if resolved == self._checkout:
            return False
        self._checkout = resolved
        self._selected_path = ""
        self._changes = None
        return True

    def set_diff_scope(self, scope: type[DiffScope]) -> bool:
        if scope is self._scope:
            return False
        self._scope = scope
        self._selected_path = ""
        return True

    def set_selected_file(self, path: str) -> bool:
        if path == self._selected_path:
            return False
        self._selected_path = path
        return True

    def changes_request(self) -> CommsCheckoutChangesTool:
        return CommsCheckoutChangesTool(
            checkout=str(self._checkout),
            scope=self._scope,
            file_path=self._selected_path,
        )

    def action_request(self, action: CheckoutAction) -> CommsCheckoutActionTool:
        return CommsCheckoutActionTool(checkout=str(self._checkout), action=action)

    def commit_action(self, message: str) -> CommitCheckoutAction:
        return CommitCheckoutAction(message=message)

    def push_action(self) -> PushCheckoutAction:
        return PushCheckoutAction()

    def create_pr_action(self, title: str = "", body: str = "") -> CreatePullRequestCheckoutAction:
        return CreatePullRequestCheckoutAction(title=title, body=body)

    def save_snapshot_action(self, label: str = "") -> SaveSnapshotCheckoutAction:
        return SaveSnapshotCheckoutAction(label=label)

    def restore_snapshot_action(self, ref: str) -> RestoreSnapshotCheckoutAction:
        return RestoreSnapshotCheckoutAction(ref=ref)

    def remove_worktree_action(self) -> RemoveWorktreeCheckoutAction:
        return RemoveWorktreeCheckoutAction()

    @staticmethod
    def format_header(changes: CheckoutChanges) -> str:
        if not changes.is_git_repo:
            return f"{Path(changes.checkout).name} · not a git repository"
        parts = [changes.branch or "detached"]
        if changes.head_sha:
            parts.append(changes.head_sha)
        if changes.upstream:
            parts.append(f"↑{changes.ahead} ↓{changes.behind}")
        if changes.is_worktree:
            parts.append("worktree")
        count = len(changes.files)
        parts.append("clean" if count == 0 else f"{count} {'file' if count == 1 else 'files'}")
        return " · ".join(parts)

    @staticmethod
    def format_file_row(change: CheckoutFileChange) -> str:
        delta = ""
        if change.added or change.removed:
            delta = f"  +{change.added} -{change.removed}"
        return f"{change.status}  {change.path}{delta}"

    @staticmethod
    def format_diff_placeholder(changes: CheckoutChanges) -> str:
        if not changes.is_git_repo:
            return "This checkout is not a git repository."
        if not changes.files:
            if changes.scope is BranchDiffScope:
                base = changes.base_ref or "main"
                return f"No commits ahead of {base}."
            return "Working tree is clean."
        return changes.diff or "(no textual diff)"

    async def load_changes(
        self,
        core_getter: Callable[[], object | None],
        run_thread: Callable,
    ) -> CheckoutChanges | None:
        core = core_getter()
        if core is None:
            self.present_changes_error("No active bus connection.")
            return None
        self._loading = True
        request = self.changes_request()
        try:
            result = await run_thread(core.call, request)
        except Exception as error:
            self.present_changes_error(str(error))
            return None
        finally:
            self._loading = False
        self._changes = result
        self.present_changes(result)
        return result

    async def execute_action(
        self,
        core_getter: Callable[[], object | None],
        run_thread: Callable,
        action: CheckoutAction,
    ) -> CheckoutActionResult | None:
        core = core_getter()
        if core is None:
            self.present_changes_error("No active bus connection.")
            return None
        request = self.action_request(action)
        try:
            result = await run_thread(core.call, request)
        except Exception as error:
            self.present_changes_error(str(error))
            return None
        self.present_changes_notice(result.summary)
        await self.load_changes(core_getter, run_thread)
        return result

    def present_changes(self, changes: CheckoutChanges) -> None:
        """Compute toolkit-neutral rows/labels once and hand them to the frontend."""
        file_rows = [("", f"All changed files ({len(changes.files)})")]
        selected_row = 0
        for idx, entry in enumerate(changes.files, start=1):
            file_rows.append((entry.path, self.format_file_row(entry)))
            if entry.path == changes.selected_path:
                selected_row = idx
        self.apply_changes_presentation(
            changes,
            header=self.format_header(changes),
            file_rows=tuple(file_rows),
            selected_row=selected_row,
            diff_text=self.format_diff_placeholder(changes),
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
        """Render prepared changes strings and rows in the concrete frontend widget."""

    def present_changes_error(self, message: str) -> None:
        """Surface a read or git action failure in the concrete frontend widget."""

    def present_changes_notice(self, message: str) -> None:
        """Surface a completed git action summary in the concrete frontend widget."""
