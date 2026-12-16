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

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QLabel,
    QWidget,
)
from metaclass_registry.declared_family import DeclaredFamily, ModuleMembers
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from ui_theme.scheme import MutedColour

from toad.client import platform as toad_platform
from toad.client.session_settings import SessionSettingsPanel
from toad.client.menu_entry import MenuEntry
from toad.client.session_scope import NoConversationView
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_filter import SidebarFilter
from toad.client.sidebar_panels import ActionPropertiesPanel, ViewActionsPanel
from toad.qt.command_form import QtCommandForm
from toad.qt.core_events import QtCoreObserver
from toad.qt.menu import QtMenuRow, platform_input
from toad.qt.metrics import delete_layout_widgets
from toad.qt.qt_types import QtShownOnce
from toad.qt.scrolled_page import QtScrolledPage
from toad.qt.sidebar_panel import QtPanelEntry, QtPanelMenu, QtSidebarShell
from toad.settings_schema import ContextMenuSettings
from toad.thread_identity import SessionIdentity
from toad.thread_sidebar_declarations import (
    BindsConversationView,
    ProjectSidebarPanel,
    ThreadSidebarContents,
    ThreadSidebarPanel,
)
from toad.client.settings_panel import SettingsPanel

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
    def create(cls, pane: ThreadSettingsPane) -> QWidget: ...

    @classmethod
    def bind_panel(cls, panel: QWidget, pane: ThreadSettingsPane) -> None:
        panel.bind(pane._view)

    @classmethod
    def build(cls, pane: ThreadSettingsPane) -> QWidget:
        panel = cls.create(pane)
        panel.setVisible(False)
        cls.bind_panel(panel, pane)
        return panel


class QtActionProperties(QtShownOnce, ActionPropertiesPanel, QtCommandForm):
    """One backend configuration operation as a settings-pane page, as Textual's
    `ActionProperties`: the embedded command form, submitting through the shared writer."""

    reset_requested = Signal()

    def __init__(self, host, context, definition, fields, parent: QWidget | None = None,
                 *, refresh: Callable[[], None]) -> None:
        self.context = context
        super().__init__(host, definition, context.title, fields, context.observed.core, parent)
        self.reset_requested.connect(refresh)

    def request_configuration_refresh(self) -> None:
        self.reset_requested.emit()

    def on_first_show(self) -> None:
        """The form asks Core for its choices once it is first picked, as Textual's
        `PanelMenu` mounts a page (and its draft opens) only when it is selected."""
        self.open_draft()


class QtViewActions(ViewActionsPanel, QtCoreObserver, QtScrolledPage, metaclass=PyQtWidgetMeta):
    """The viewed object's right-click options inside the view settings bar, reusing
    `QtMenuRow` so every action renders and activates identically to right-click."""

    def __init__(self, view, renderer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.input_modality = platform_input()
        self._view = view
        self.app = view.app
        self.menu_settings: ContextMenuSettings = view.app.settings.ui.context_menu
        self._renderer = renderer
        self._load_task: asyncio.Task | None = None
        self._rows = self.widget()
        self._rows.setObjectName("toad-view-actions-rows")
        self._layout = self.column
        self._layout.setSpacing(0)
        self._layout.addStretch(1)
        renderer.themed(self, self.paint_colours)
        self.observe_actions(view)

    def paint_colours(self) -> None:
        muted = self._renderer.theme(MutedColour)
        modality = toad_platform.host.input_modality
        self.setStyleSheet(
            "#toad-view-actions-rows { background: transparent; border: none; }"
            + QtMenuRow.row_stylesheet(self._renderer, modality)
            + f"#toad-view-actions-empty {{ color: {muted}; }}"
        )

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.refresh_actions()

    def refresh_actions(self) -> None:
        """Reopening or updating the viewed object reads fresh action defaults."""
        self.finish()
        self._load_task = asyncio.ensure_future(self.refresh_entries())

    async def refresh_entries(self) -> None:
        try:
            entries = await self.menu_entries_for(self._view)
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
            QtMenuRow.add_rows(
                self._layout, entries, self, self._chose, self._rows, settings=self.menu_settings,
            )
        self._layout.addStretch(1)

    def _chose(self, entry: MenuEntry) -> None:
        entry.run()

    def finish(self) -> None:
        if self._load_task is not None and not self._load_task.done():
            self._load_task.cancel()

    def release_page(self) -> None:
        self.close_core_events()
        self.finish()
        self.deleteLater()


class ThreadSettingsPane(BindsConversationView, ThreadSidebarContents[QtPanelEntry], QtSidebarShell, metaclass=PyQtWidgetMeta):
    """The open view's sidebar content, as Textual's `ThreadSidebar`: the search over its
    panels, one picked at a time (`QtPanelMenu`). The entries come from the shared
    `ThreadSidebarPanel` family (each drawn by the Qt panel whose `panel_type` names it) and
    then the view's Settings page (`SettingsPanel`), as
    `ThreadSidebar.panel_entries` lists them: a setting declared once shows on both frontends
    with no Qt code. The search filters the panels' rows (the Comms relationships)."""

    def __init__(self, app, parent: QWidget | None = None, *, project_path: Path) -> None:
        self.app = app
        self._search = SidebarFilter()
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
        self._roster_dirty = False
        self._actions_dirty = False
        self.menu = QtPanelMenu(SidebarState())
        super().__init__(self._search, self.menu, app.action_keys, parent)

        # Build and import each roster panel lazily on first access directly from
        # `ThreadSidebarPanel` so a new declared panel joins Qt automatically without
        # mirroring the roster in a second mapping.
        self._roster_by_type: dict[type[ThreadSidebarPanel], QtPanelEntry] = {}
        roster: list[QtPanelEntry] = []
        for panel_type in ThreadSidebarPanel.members_with(ThreadSidebarPanel):
            entry = QtPanelEntry(
                panel_type.panel_spec(),
                partial(self._build_sidebar_panel, panel_type.qt_panel_module()),
                (),
                panel_type,
                controls_of=lambda panel: panel.sidebar_controls(),
            )
            self._roster_by_type[panel_type] = entry
            roster.append(entry)
        self._roster = tuple(roster)

    def _build_sidebar_panel(self, module_name: str) -> QWidget:
        return DeferredSidebarPanel.member_named(module_name).build(self)

    def show_project(self, path: Path) -> None:
        entry = self._roster_by_type[ProjectSidebarPanel]
        if entry.built():
            entry.widget.show_project(path)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if self._roster_dirty:
            self._roster_dirty = False
            self._sync_built_panels(self._view)
        if self._actions_dirty:
            self.refresh_actions()

    def _sync_built_panels(self, view) -> None:
        for entry in self._roster:
            if entry.built():
                entry.widget.bind(view)
        for actions in self.menu.findChildren(QtViewActions):
            actions.refresh_actions()

    def _already_bound(self, view, revision) -> bool:
        if self._roster_dirty and self.isVisible():
            return False
        if not self.menu.entries:
            return False
        return view is self._view and revision is self._shown_revision

    def bind(self, view) -> None:
        """Follow the view the tab now shows: a conversation, or the welcome, whose
        `NoConversationView` answers absent members. Keeps `menu.entries` populated lazily
        (`QtPanelMenu.show_entries` skips realizing widgets while hidden) and defers rebinding
        already-built panels plus `refresh_actions` until `showEvent` when folded/hidden."""
        revision = self.app.coordination_access.revision
        if self._already_bound(view, revision):
            return
        listed = view is self._view and bool(self.menu.entries)
        self._view, self._shown_revision = view, revision
        if not listed:
            self._release_view_entries()
            entries = self.thread_entries(view)
            self._view_entries = entries[len(self._roster):]
            self.menu.show_entries(entries)
        if not self.isVisible():
            self._roster_dirty = True
            self.refresh_actions()
            return
        self._roster_dirty = False
        for entry in self._roster:
            if entry.built():
                entry.widget.bind(view)
        if listed:
            for actions in self.menu.findChildren(QtViewActions):
                actions.refresh_actions()
        self.refresh_actions()

    def refresh_actions(self) -> None:
        """Read the current declarations after a view update or discarded draft."""
        if self._actions_task is not None:
            self._actions_task.cancel()
            self._actions_task = None
        if not self.isVisible():
            self._actions_dirty = True
            return
        self._actions_dirty = False
        self._actions_task = asyncio.ensure_future(self._load_actions(self._view))

    async def _load_actions(self, view) -> None:
        """Read Core's original configuration forms and embed them in Comms."""
        try:
            declarations = await self.app.preparation.run_thread(view.configuration_actions)
        except CLI_FAILURES as error:
            self.app.show_error(error, "Object settings")
            return
        if view is not self._view:
            return
        if not declarations:
            return
        panel = view.configuration_action_panel()
        retained = {form.definition.declaration: form
                    for form in self.menu.findChildren(QtActionProperties) if form.draft_alive()}
        additions = []
        for context, action, fields in declarations:
            if action.declaration in retained:
                await retained[action.declaration].refresh_configuration(context, action, fields)
            else:
                additions.append(QtPanelEntry(
                    panel, partial(QtActionProperties, self.app, context, action, fields,
                                   refresh=self.refresh_actions),
                    (), action.declaration))
        self._view_entries += tuple(additions)
        self.menu.add_configuration_forms(panel, tuple(entry.widget for entry in additions))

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
            SettingsPanel.panel_spec,
            lambda: DeferredQtPanel.member_named("settings_properties").build(
                self.app, view, self.app.renderer,
            ),
            (), SettingsPanel.panel_identity,
        )

    def session_settings_entry(self, view) -> QtPanelEntry:
        return QtPanelEntry(
            SessionSettingsPanel.panel_spec,
            lambda: DeferredQtPanel.member_named("session_properties").build(view),
            (), SessionSettingsPanel.panel_identity,
        )

    def present(self) -> None:
        for entry in self._roster:
            if entry.built():
                entry.widget.present()

    def retire_all(self) -> None:
        if self._actions_task is not None:
            self._actions_task.cancel()
        for entry in self._roster:
            if entry.built():
                entry.widget.retire()
