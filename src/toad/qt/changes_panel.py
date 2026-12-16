"""Qt Changes sidebar panel over the shared ``ChangesPanelView`` owner.

Displays branch metadata, Working tree / Branch vs main scope toggle, changed file list,
color-coded unified diff view, and Commit / Push / Open PR actions wired directly to Core's
``CommsCheckoutChangesTool`` and ``CommsCheckoutActionTool``.
"""

from __future__ import annotations

import asyncio
from agent_comms.transport.request import CoreAccess
from functools import partial
from pathlib import Path

from agent_comms.projects.checkout_changes_wire import (
    CheckoutChanges,
    DiffScope,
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
    BackgroundColour,
    ErrorColour,
    FloatHoverToneColour,
    FloatToneColour,
    ForegroundColour,
    MutedColour,
    RuleColour,
    SuccessColour,
)

from toad.client.changes_panel import ChangesPanelView
from toad.qt.metrics import UiGap
from toad.qt.placement import DeferredSidebarPanel
from toad.thread_sidebar_declarations import ChangesSidebarPanel, ThreadSidebarPanelBody
from toad.qt.qt_types import hbox, vbox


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


class QtChangesPanel(ThreadSidebarPanelBody, ChangesPanelView, QWidget):
    """Qt right-sidebar Changes & Diff panel inheriting shared ``ChangesPanelView``."""

    panel_type = ChangesSidebarPanel
    _FILE_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, app, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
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
        self.commit_input.returnPressed.connect(self._on_commit)
        self.commit_button = QPushButton("Commit", self)
        self.commit_button.clicked.connect(self._on_commit)
        commit_bar.addWidget(self.commit_input, 1)
        commit_bar.addWidget(self.commit_button)
        outer.addLayout(commit_bar)

        actions_bar = hbox(spacing=UiGap.tight)
        self.push_button = QPushButton("Push", self)
        self.push_button.clicked.connect(self._on_push)
        self.pr_button = QPushButton("Open PR", self)
        self.pr_button.clicked.connect(self._on_create_pr)
        self.snapshot_button = QPushButton("Snapshot", self)
        self.snapshot_button.setToolTip("Save non-invasive working-tree snapshot")
        self.snapshot_button.clicked.connect(self._on_save_snapshot)
        self.restore_button = QPushButton("Restore", self)
        self.restore_button.setToolTip("Restore latest saved snapshot (saves pre-restore backup)")
        self.restore_button.setVisible(False)
        self.restore_button.clicked.connect(self._on_restore_latest)
        self.remove_wt_button = QPushButton("Remove WT", self)
        self.remove_wt_button.setToolTip("Remove clean linked git worktree")
        self.remove_wt_button.setVisible(False)
        self.remove_wt_button.clicked.connect(self._on_remove_worktree)
        actions_bar.addWidget(self.push_button)
        actions_bar.addWidget(self.pr_button)
        actions_bar.addWidget(self.snapshot_button)
        actions_bar.addWidget(self.restore_button)
        actions_bar.addWidget(self.remove_wt_button)
        actions_bar.addStretch(1)
        outer.addLayout(actions_bar)

        self.status_label = QLabel("", self)
        self.status_label.setObjectName("toad-changes-status")
        self.status_label.setWordWrap(True)
        self.status_label.setVisible(False)
        outer.addWidget(self.status_label)

        app.renderer.themed(self, self._paint_theme)

    def _paint_theme(self) -> None:
        r = self._app.renderer
        fg = r.theme(ForegroundColour)
        muted = r.theme(MutedColour)
        bg = r.theme(BackgroundColour)
        surface = r.theme(FloatToneColour)
        hover = r.theme(FloatHoverToneColour)
        rule = r.theme(RuleColour)
        row_rule = r.theme_rgba(RuleColour, 90)
        accent = r.theme(AccentColour)
        self.setStyleSheet(
            f"#toad-changes-header {{ color: {fg}; font-weight: bold; }}"
            f"#toad-changes-status {{ color: {muted}; }}"
            f"#toad-changes-files, #toad-changes-diff {{ background: {bg}; color: {fg};"
            f" border: 1px solid {rule}; border-radius: 4px; outline: 0; }}"
            f"#toad-changes-files {{ padding: 0; }}"
            f"#toad-changes-files::item {{ padding: 3px 6px; border-bottom: 1px solid {row_rule}; }}"
            f"#toad-changes-files::item:hover {{ background: {hover}; }}"
            f"#toad-changes-files::item:selected {{ background: {hover}; color: {fg};"
            f" border-left: 2px solid {accent}; }}"
            f"#toad-changes-commit {{ background: {bg}; color: {fg}; placeholder-text-color: {muted};"
            f" border: 1px solid {rule}; border-radius: 4px; padding: 4px 8px; }}"
            f"#toad-changes-commit:focus {{ border-color: {accent}; }}"
            f"QPushButton {{ background: {surface}; color: {fg}; border: 1px solid {rule};"
            f" border-radius: 4px; padding: 3px 8px; }}"
            f"QPushButton:hover, QPushButton:pressed {{ background: {hover}; }}"
            f"QPushButton:checked {{ border-color: {accent}; color: {accent}; }}"
        )
        self._highlighter.apply_theme()

    def _core(self) -> CoreAccess:
        access = self._app.coordination_access
        if self._view is not None and self._view.coordination_root:
            return access.observing(self._view.coordination_root).core
        return access.open_current().core

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def bind(self, view) -> None:
        self._view = view
        checkout = (view.view_project() or self._app.project_dir).path
        changed = self.set_checkout(checkout)
        if self.isVisible() and (changed or self.current_changes is None):
            self.refresh_changes()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt virtual method name
        super().showEvent(event)
        self.refresh_changes()

    def present(self) -> None:
        if self.isVisible():
            self.refresh_changes()

    def refresh_changes(self) -> None:
        self._spawn(self.load_changes(self._core, self._app.preparation.run_thread))

    def _pick_scope(self, scope: type[DiffScope]) -> None:
        for member, button in self.scope_buttons.items():
            button.setChecked(member is scope)
        if self.set_diff_scope(scope):
            self.refresh_changes()

    def _on_file_selected(self, current: QListWidgetItem | None, _prev) -> None:
        if current is None:
            return
        path = str(current.data(self._FILE_ROLE) or "")
        if self.set_selected_file(path):
            self.refresh_changes()

    def _on_commit(self) -> None:
        message = self.commit_input.text().strip()
        if not message:
            self.present_changes_error("Enter a commit message first.")
            return
        self.commit_input.clear()
        self._spawn(
            self.execute_action(
                self._core, self._app.preparation.run_thread, self.commit_action(message)
            )
        )

    def _on_push(self) -> None:
        self._spawn(
            self.execute_action(
                self._core, self._app.preparation.run_thread, self.push_action()
            )
        )

    def _on_create_pr(self) -> None:
        title = self.commit_input.text().strip()
        self._spawn(
            self.execute_action(
                self._core, self._app.preparation.run_thread, self.create_pr_action(title=title)
            )
        )

    def _on_save_snapshot(self) -> None:
        label = self.commit_input.text().strip() or "Manual snapshot"
        self._spawn(
            self.execute_action(
                self._core, self._app.preparation.run_thread, self.save_snapshot_action(label)
            )
        )

    def _on_restore_latest(self) -> None:
        changes = self.current_changes
        if changes is None or not changes.snapshots:
            self.present_changes_error("No saved snapshots for this checkout.")
            return
        latest = changes.snapshots[0]
        self._spawn(
            self.execute_action(
                self._core,
                self._app.preparation.run_thread,
                self.restore_snapshot_action(latest.ref),
            )
        )

    def _on_remove_worktree(self) -> None:
        self._spawn(
            self.execute_action(
                self._core, self._app.preparation.run_thread, self.remove_worktree_action()
            )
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
        self.header_label.setText(header)
        self.restore_button.setVisible(bool(changes.snapshots))
        if changes.snapshots:
            latest = changes.snapshots[0]
            self.restore_button.setToolTip(f"Restore snapshot {latest.commit}: {latest.label}")
        self.remove_wt_button.setVisible(changes.is_worktree)
        self.file_list.blockSignals(True)
        try:
            self.file_list.clear()
            for path, label in file_rows:
                item = QListWidgetItem(label)
                item.setData(self._FILE_ROLE, path)
                self.file_list.addItem(item)
            self.file_list.setCurrentRow(selected_row)
        finally:
            self.file_list.blockSignals(False)
        self.diff_view.setPlainText(diff_text)

    def present_changes_error(self, message: str) -> None:
        self.status_label.setText(message)
        self.status_label.setVisible(True)

    def present_changes_notice(self, message: str) -> None:
        self.status_label.setText(message)
        self.status_label.setVisible(True)


class ChangesPanelDeferredSidebarPanel(DeferredSidebarPanel):
    @classmethod
    def build(cls, pane) -> QtChangesPanel:
        panel = QtChangesPanel(pane.app, pane)
        panel.setVisible(False)
        panel.bind(pane._view)
        return panel
