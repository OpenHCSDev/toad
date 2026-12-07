"""The Qt sidebars' Toad-specific pieces; the surfaces themselves are `toad.qt.side_bar`.

  - `ThreadSettingsPane`: the thread sidebar's content. Iterates the shared panel roster
    declared in `toad.thread_sidebar_declarations` so the sections Qt draws match the panels
    Textual composes; every roster entry has a Qt body (a `ThreadSidebarPanelBody`), and an
    entry without one fails loud when the pane is built.

Text that will not fit the 412 px width is an ElidedLine, so a long thread name shows its
overflow rather than widening the window.
"""

from __future__ import annotations

from abc import abstractmethod
import asyncio
from collections.abc import Callable
from functools import partial
from pathlib import Path

from agent_comms.cli_support.cli_failures import CLI_FAILURES
from agent_comms.nominal.declared_family import DeclaredFamily, ModuleMembers

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from ui_theme.scheme import FloatHoverToneColour, MutedColour

from toad.client import platform as toad_platform
from toad.client.session_settings import SessionSettingsPanel
from toad.client.menu_entry import MenuEntry
from toad.client.session_scope import NoConversationView
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_filter import SidebarFilter
from toad.client.sidebar_panels import ActionPropertiesPanel, SettingsPanelMeta, ViewActionsPanel
from toad.qt.command_form import QtCommandForm
from toad.qt.menu import QtMenuRow, platform_input
from toad.qt.metrics import delete_layout_widgets
from toad.qt.sidebar_panel import QtPanelEntry, QtPanelMenu, QtSidebarShell
from toad.thread_identity import SessionIdentity
from toad.thread_sidebar_declarations import (
    ChangesSidebarPanel,
    CommsSidebarPanel,
    ContextSidebarPanel,
    PlanSidebarPanel,
    ProjectSidebarPanel,
    TerminalSidebarPanel,
    ThreadSidebarContents,
    ThreadSidebarPanel,
)

__all__ = [
    "DeferredQtPanel",
    "DeferredSidebarPanel",
    "QtViewActions",
    "ThreadSettingsPane",
]


class DeferredQtPanel(
    DeclaredFamily,
    affix="DeferredQtPanel",
    discovery_package="toad.qt.settings_forms",
):
    """Qt panel factories discovered on first open so ``ParameterFormManager`` / ``magicgui``
    stay off client cold start."""

    @classmethod
    @abstractmethod
    def build(cls, *args, **kwargs) -> QWidget: ...


class DeferredSidebarPanel(
    ModuleMembers,
    DeclaredFamily,
    affix="DeferredSidebarPanel",
    discovery_package="toad.qt",
):
    """Right-sidebar panel factories loaded one module at a time when first opened."""

    @classmethod
    @abstractmethod
    def build(cls, pane: ThreadSettingsPane) -> QWidget: ...


class QtActionProperties(ActionPropertiesPanel, QtCommandForm):
    """One backend configuration operation as a settings-pane page, as Textual's
    `ActionProperties`: the embedded command form, submitting through the shared writer."""

    def __init__(self, host, context, definition, fields, parent: QWidget | None = None) -> None:
        self.context = context
        super().__init__(host, definition, context.title, fields, context.observed.core, parent)
        self._drafted = False

    def showEvent(self, event) -> None:  # type: ignore[override]
        """The form asks Core for its choices once it is first picked, as Textual's
        `PanelMenu` mounts a page (and its draft opens) only when it is selected."""
        super().showEvent(event)
        if not self._drafted:
            self._drafted = True
            self.open_draft()


class QtViewActions(ViewActionsPanel, QScrollArea, metaclass=PyQtWidgetMeta):
    """The viewed object's right-click options inside the view settings bar, reusing
    `QtMenuRow` so every action renders and activates identically to right-click."""

    def __init__(self, view, renderer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.input_modality = platform_input()
        self._view = view
        self._renderer = renderer
        self._loaded = False
        self._load_task: asyncio.Task | None = None
        self._rows = QWidget(self)
        self._rows.setObjectName("toad-view-actions-rows")
        self._layout = QVBoxLayout(self._rows)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._layout.addStretch(1)
        self.setWidget(self._rows)
        renderer.themed(self, self.paint_colours)

    def paint_colours(self) -> None:
        hover = self._renderer.theme(FloatHoverToneColour)
        muted = self._renderer.theme(MutedColour)
        modality = toad_platform.host.input_modality
        self.setStyleSheet(
            "#toad-view-actions-rows { background: transparent; border: none; }"
            "QPushButton { background: transparent; border: none; border-radius: 0; padding: 0; text-align: left; }"
            + modality.hover_or_pressed("QPushButton", f"background: {hover};")
            + f"#toad-menu-description, #toad-view-actions-empty {{ color: {muted}; }}"
        )

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            self._load_task = asyncio.ensure_future(self.refresh_entries())

    async def refresh_entries(self) -> None:
        try:
            entries = await self._view.view_menu_entries()
        except CLI_FAILURES as error:
            self._view.app.show_error(error, "View actions")
            return
        self.show_entries(entries)

    def show_entries(self, entries: tuple[MenuEntry, ...]) -> None:
        delete_layout_widgets(self._layout)
        if not entries:
            empty = QLabel("No actions for this view.", self._rows)
            empty.setObjectName("toad-view-actions-empty")
            self._layout.addWidget(empty)
        else:
            for entry in entries:
                self._layout.addWidget(QtMenuRow(entry, self, self._chose, parent=self._rows))
        self._layout.addStretch(1)

    def _chose(self, entry: MenuEntry) -> None:
        entry.run()

    def finish(self) -> None:
        if self._load_task is not None and not self._load_task.done():
            self._load_task.cancel()

    def release_page(self) -> None:
        self.finish()
        self.deleteLater()


class ThreadSettingsPane(ThreadSidebarContents[QtPanelEntry], QtSidebarShell, metaclass=PyQtWidgetMeta):
    """The open view's sidebar content, as Textual's `ThreadSidebar`: the search over its
    panels, one picked at a time (`QtPanelMenu`). The entries come from the shared
    `ThreadSidebarPanel` family (each drawn by the Qt panel whose `panel_type` names it) and
    then the view's Settings page (`SettingsPanel`), as
    `ThreadSidebar.panel_entries` lists them: a setting declared once shows on both frontends
    with no Qt code. The search filters the panels' rows (the Comms relationships)."""

    def __init__(self, app, parent: QWidget | None = None, *, project_path: Path) -> None:
        self.app = app
        self._search = SidebarFilter()
        self._project_path = project_path
        # Shared per-thread context intents — survive widget retirement, as Textual's
        # `ContextSessionPanel.intents`.
        self._context_intents: dict[SessionIdentity, object] = {}
        self._view = NoConversationView()
        # The coordination revision the panels last read the bound view's thread at.
        self._shown_revision = None
        # The entries built for the bound view (its settings and actions), released when the
        # view changes; the roster panels follow every view.
        self._view_entries: tuple[QtPanelEntry, ...] = ()
        self._actions_task: asyncio.Task | None = None
        self.menu = QtPanelMenu(SidebarState())
        super().__init__(self._search, self.menu, app.action_keys, parent)

        # Build and import each roster panel lazily on first access so app startup and
        # collapsed-sidebar tab switches never import or lay out six hidden panel trees.
        builders: dict[type[ThreadSidebarPanel], tuple[str, Callable[[QWidget], tuple[QWidget, ...]] | None]] = {
            CommsSidebarPanel: ("thread_comms_panel", lambda panel: (panel.sort,)),
            PlanSidebarPanel: ("plan_panel", None),
            ProjectSidebarPanel: ("project_panel", None),
            ChangesSidebarPanel: ("changes_panel", None),
            TerminalSidebarPanel: ("terminal_panel", None),
            ContextSidebarPanel: ("context_panel", None),
        }
        # A family member with no Qt body is a missing port: building the pane fails on it.
        self._roster_by_type: dict[type[ThreadSidebarPanel], QtPanelEntry] = {}
        roster: list[QtPanelEntry] = []
        for panel_type in ThreadSidebarPanel.members_with(ThreadSidebarPanel):
            module_name, controls_of = builders[panel_type]
            entry = QtPanelEntry(
                panel_type.panel_spec(),
                partial(self._build_sidebar_panel, module_name),
                (),
                panel_type,
                controls_of=controls_of,
            )
            self._roster_by_type[panel_type] = entry
            roster.append(entry)
        self._roster = tuple(roster)

    def _build_sidebar_panel(self, module_name: str) -> QWidget:
        return DeferredSidebarPanel.member_named(module_name).build(self)

    @property
    def _comms_panel(self):
        return self._roster_by_type[CommsSidebarPanel].widget

    @property
    def _plan_panel(self):
        return self._roster_by_type[PlanSidebarPanel].widget

    @property
    def _project_panel(self):
        return self._roster_by_type[ProjectSidebarPanel].widget

    @property
    def _changes_panel(self):
        return self._roster_by_type[ChangesSidebarPanel].widget

    @property
    def _terminal_panel(self):
        return self._roster_by_type[TerminalSidebarPanel].widget

    @property
    def _context_panel(self):
        return self._roster_by_type[ContextSidebarPanel].widget

    def show_project(self, path: Path) -> None:
        self._project_path = path
        entry = self._roster_by_type[ProjectSidebarPanel]
        if entry.built():
            entry.widget.show_project(path)

    def bind(self, view) -> None:
        """Follow the view the tab now shows: a conversation, or the welcome, whose
        `NoConversationView` answers absent members. Only already-realized panels bind here;
        unrealized panels bind when first shown (`_build_sidebar_panel`). The window binds on every
        layout pass and observation update, so we skip when neither view nor revision changed."""
        revision = self.app.coordination_access.revision
        if view is self._view and revision is self._shown_revision:
            return
        listed = view is self._view and bool(self.menu.entries)
        self._view, self._shown_revision = view, revision
        for panel_type in (
            CommsSidebarPanel,
            PlanSidebarPanel,
            ChangesSidebarPanel,
            TerminalSidebarPanel,
            ContextSidebarPanel,
        ):
            entry = self._roster_by_type[panel_type]
            if entry.built():
                entry.widget.bind(view)
        project_entry = self._roster_by_type[ProjectSidebarPanel]
        if project_entry.built():
            project_entry.widget.show_project((view.view_project() or self.app.project_dir).path)
        if listed:
            return
        self._release_view_entries()
        entries = self.thread_entries(view)
        self._view_entries = entries[len(self._roster):]
        self.menu.show_entries(entries)
        self._actions_task = asyncio.ensure_future(self._load_actions(view))

    async def _load_actions(self, view) -> None:
        """The view's backend configuration operations, read off the UI loop and listed after
        its settings, as Textual's `PanelMenu.load_configuration` lists them."""
        try:
            declarations = await self.app.preparation.run_thread(view.configuration_actions)
        except CLI_FAILURES as error:
            self.app.show_error(error, "Object settings")
            return
        if view is not self._view:
            return
        actions = tuple(
            QtPanelEntry(view.configuration_action_panel(action), partial(QtActionProperties, self.app, context, action, fields),
                         (), action.declaration)
            for context, action, fields in declarations)
        self._view_entries += actions
        self.menu.add_entries(actions)

    def _release_view_entries(self) -> None:
        if self._actions_task is not None:
            self._actions_task.cancel()
        for entry in self._view_entries:
            entry.release_page()
        self._view_entries = ()

    def roster_entries(self) -> tuple[QtPanelEntry, ...]:
        return self._roster

    def view_action_entries(self, view) -> tuple[QtPanelEntry, ...]:
        return (
            QtPanelEntry(
                ViewActionsPanel.panel_spec,
                partial(QtViewActions, view, self.app.renderer),
                (),
                ViewActionsPanel.panel_identity,
            ),
        )

    def settings_entry(self, view) -> QtPanelEntry:
        return QtPanelEntry(
            SettingsPanelMeta.panel_spec,
            lambda: DeferredQtPanel.member_named("settings_properties").build(
                self.app, view, self.app.renderer,
            ),
            (), SettingsPanelMeta.panel_identity,
        )

    def session_settings_entry(self, view) -> QtPanelEntry:
        return QtPanelEntry(
            SessionSettingsPanel.panel_spec,
            lambda: DeferredQtPanel.member_named("session_properties").build(view),
            (), SessionSettingsPanel.panel_identity,
        )

    def present(self) -> None:
        for panel_type in (CommsSidebarPanel, ChangesSidebarPanel, ContextSidebarPanel):
            entry = self._roster_by_type[panel_type]
            if entry.built():
                entry.widget.present()
