"""Qt Changes sidebar panel over the shared ``ChangesPanelView`` owner.

Displays branch metadata, Working tree / Branch vs main scope toggle, changed file list,
color-coded unified diff view, and Commit / Push / Open PR actions wired directly to Core's
``CommsCheckoutChangesTool`` and ``CommsCheckoutActionTool``.
"""

from __future__ import annotations

import asyncio
from agent_comms.transport.request import CoreAccess
from functools import partial

from agent_comms.projects.checkout_changes_wire import (
    BranchDiffScope,
    CheckoutChanges,
    DiffScope,
    WorkingTreeDiffScope,
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont, QSyntaxHighlighter, QTextCharFormat
from PySide6.QtWidgets import (
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QWidget,
)
from ui_theme.scheme import (
    AccentColour,
    ErrorColour,
    MutedColour,
    SuccessColour,
)

from toad.client.changes_panel import ChangesPanelView
from toad.qt.metrics import UiGap
from toad.qt.placement import DeferredSidebarPanel
from toad.thread_sidebar_declarations import ChangesSidebarPanel
from toad.qt.qt_types import QtThreadSidebarPanelBody, hbox, populate_list_widget, vbox


class _UnifiedDiffHighlighter(QSyntaxHighlighter):
    """Lightweight unified-diff syntax coloring driven by the live theme renderer."""

    def __init__(self, document, renderer) -> None:
        super().__init__(document)
        self._renderer = renderer
        self._added = QTextCharFormat()
        self._removed = QTextCharFormat()
        self._hunk = QTextCharFormat()
        self._header = QTextCharFormat()
        self.apply_theme()

    def apply_theme(self) -> None:
        self._added.setForeground(QColor(self._renderer.theme(SuccessColour)))
        self._removed.setForeground(QColor(self._renderer.theme(ErrorColour)))
        self._hunk.setForeground(QColor(self._renderer.theme(AccentColour)))
        self._header.setForeground(QColor(self._renderer.theme(MutedColour)))
        self._header.setFontWeight(QFont.Weight.Bold)
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:  # noqa: N802 - Qt virtual method name
        if text.startswith("+++") or text.startswith("---") or text.startswith("diff --git"):
            self.setFormat(0, len(text), self._header)
        elif text.startswith("+"):
            self.setFormat(0, len(text), self._added)
        elif text.startswith("-"):
            self.setFormat(0, len(text), self._removed)
        elif text.startswith("@@"):
            self.setFormat(0, len(text), self._hunk)


class QtChangesPanel(ChangesPanelView, QtThreadSidebarPanelBody):
    """Qt right-sidebar Changes & Diff panel inheriting shared ``ChangesPanelView``."""

    panel_type = ChangesSidebarPanel
    _FILE_ROLE = Qt.ItemDataRole.UserRole
    DIFF_SCOPES: tuple[type[DiffScope], ...] = (WorkingTreeDiffScope, BranchDiffScope)

    def __init__(self, app, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.app = app
        self._app = app
        self._view = None
        self._tasks: set[asyncio.Task] = set()
        self.init_changes_view(app.project_dir.path)

        outer = vbox(self, spacing=UiGap.tight)

        self.header_label = QLabel("Loading changes…", self)
        self.header_label.setObjectName("toad-changes-header")
        self.header_label.setWordWrap(True)
        outer.addWidget(self.header_label)

        scope_bar = hbox(spacing=UiGap.tight)
        self.scope_buttons: dict[type[DiffScope], QPushButton] = {}
        for scope in self.DIFF_SCOPES:
            btn = QPushButton(scope.title, self)
            btn.setCheckable(True)
            btn.setChecked(scope is self.diff_scope)
            btn.clicked.connect(partial(self._pick_scope, scope))
            self.scope_buttons[scope] = btn
            scope_bar.addWidget(btn)
        self.refresh_button = QPushButton("↻", self)
        self.refresh_button.setToolTip("Refresh git status and diff")
        self.refresh_button.setFixedWidth(28)
        self.refresh_button.clicked.connect(self.refresh_changes)
        scope_bar.addStretch(1)
        scope_bar.addWidget(self.refresh_button)
        outer.addLayout(scope_bar)

        splitter = QSplitter(Qt.Orientation.Vertical, self)
        self.file_list = QListWidget(splitter)
        self.file_list.setObjectName("toad-changes-files")
        self.file_list.currentItemChanged.connect(self._on_file_selected)
        self.diff_view = QPlainTextEdit(splitter)
        self.diff_view.setObjectName("toad-changes-diff")
        self.diff_view.setReadOnly(True)
        self.diff_view.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        mono = QFont("monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        self.diff_view.setFont(mono)
        self._highlighter = _UnifiedDiffHighlighter(self.diff_view.document(), app.renderer)
        splitter.addWidget(self.file_list)
        splitter.addWidget(self.diff_view)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        outer.addWidget(splitter, 1)

        commit_bar = hbox(spacing=UiGap.tight)
        self.commit_input = QLineEdit(self)
        self.commit_input.setObjectName("toad-changes-commit")
        self.commit_input.setPlaceholderText("Commit message…")
        self.commit_input.returnPressed.connect(self.trigger_commit)
        self.commit_button = QPushButton("Commit", self)
        self.commit_button.clicked.connect(self.trigger_commit)
        commit_bar.addWidget(self.commit_input, 1)
        commit_bar.addWidget(self.commit_button)
        outer.addLayout(commit_bar)

        actions_bar = hbox(spacing=UiGap.tight)
        self.push_button = self._action_button(actions_bar, "Push", self.trigger_push)
        self.pr_button = self._action_button(actions_bar, "Open PR", self.trigger_create_pr)
        self.snapshot_button = self._action_button(
            actions_bar, "Snapshot", self.trigger_save_snapshot,
            tip="Save non-invasive working-tree snapshot",
        )
        self.restore_button = self._action_button(
            actions_bar, "Restore", self.trigger_restore_latest,
            tip="Restore latest saved snapshot (saves pre-restore backup)", hidden=True,
        )
        self.remove_wt_button = self._action_button(
            actions_bar, "Remove WT", self.trigger_remove_worktree,
            tip="Remove clean linked git worktree", hidden=True,
        )
        actions_bar.addStretch(1)
        outer.addLayout(actions_bar)

        self.status_label = QLabel("", self)
        self.status_label.setObjectName("toad-changes-status")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        outer.addWidget(self.status_label)

        app.renderer.themed(self, self._paint_theme)

    def _action_button(
        self, bar, label: str, slot, *, tip: str = "", hidden: bool = False
    ) -> QPushButton:
        btn = QPushButton(label, self)
        if tip:
            btn.setToolTip(tip)
        if hidden:
            btn.setVisible(False)
        btn.clicked.connect(slot)
        bar.addWidget(btn)
        return btn

    def _paint_theme(self) -> None:
        self.setStyleSheet(
            self._app.renderer.sidebar_panel_sheet(
                header_selector="#toad-changes-header",
                status_selector="#toad-changes-status",
                list_selector="#toad-changes-files",
                list_padding="3px 6px",
                text_selector="#toad-changes-diff",
                input_selector="#toad-changes-commit",
                checkable_buttons=True,
            )
        )
        self._highlighter.apply_theme()

    def changes_core(self) -> CoreAccess:
        access = self._app.coordination_access
        if self._view is not None and self._view.coordination_root:
            return access.observing(self._view.coordination_root).core
        return access.open_current().core

    def run_changes_work(self, coro, *, group: str, exclusive: bool = False) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def changes_input_text(self) -> str:
        return self.commit_input.text()

    def clear_changes_input(self) -> None:
        self.commit_input.clear()

    def bind(self, view) -> None:
        self._view = view
        checkout = (view.view_project() or self._app.project_dir).path
        changed = self.set_checkout(checkout)
        if self.isVisible() and (changed or self.current_changes is None):
            self.trigger_refresh()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt virtual method name
        super().showEvent(event)
        self.trigger_refresh()

    def present(self) -> None:
        if self.isVisible():
            self.trigger_refresh()

    def _pick_scope(self, scope: type[DiffScope]) -> None:
        for member, button in self.scope_buttons.items():
            button.setChecked(member is scope)
        self.pick_diff_scope(scope)

    def _on_file_selected(self, current: QListWidgetItem | None, _prev) -> None:
        if current is not None:
            self.pick_selected_file(str(current.data(self._FILE_ROLE) or ""))

    def apply_changes_presentation(
        self,
        changes: CheckoutChanges,
        *,
        header: str,
        file_rows: tuple[tuple[str, str], ...],
        selected_row: int,
        diff_text: str,
    ) -> None:
        self.header_label.setText(header)
        self.restore_button.setVisible(bool(changes.snapshots))
        if changes.snapshots:
            latest = changes.snapshots[0]
            self.restore_button.setToolTip(f"Restore snapshot {latest.commit}: {latest.label}")
        self.remove_wt_button.setVisible(changes.is_worktree)
        populate_list_widget(
            self.file_list,
            ((label, path, "") for path, label in file_rows),
            role=int(self._FILE_ROLE),
            selected_row=selected_row,
            block_signals=True,
        )
        self.diff_view.setPlainText(diff_text)

    def set_changes_status(self, message: str) -> None:
        self.status_label.setText(message)
        self.status_label.setVisible(True)


class ChangesPanelDeferredSidebarPanel(DeferredSidebarPanel):
    @classmethod
    def build(cls, pane) -> QtChangesPanel:
        panel = QtChangesPanel(pane.app, pane)
        panel.setVisible(False)
        panel.bind(pane._view)
        return panel
