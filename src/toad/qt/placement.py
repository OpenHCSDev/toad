"""The Qt sidebars' Toad-specific pieces; the surfaces themselves are `toad.qt.side_bar`.

  - `ThreadSettingsPane`: the thread sidebar's content. Iterates the shared panel roster
    declared in `toad.thread_sidebar_declarations` so the sections Qt draws match the panels
    Textual composes; every roster entry has a Qt body (a `ThreadSidebarPanelBody`), and an
    entry without one fails loud when the pane is built.

Text that will not fit the 412 px width is an ElidedLine, so a long thread name shows its
overflow rather than widening the window.
"""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path

from agent_comms.cli_support.cli_failures import CLI_FAILURES

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from formbridge.forms.placeholder_wording import DEFAULT_WORDING, PlaceholderWording
from objectstate import ObjectState
from pyqt_reactive.forms.parameter_form_manager import FormManagerConfig, ParameterFormManager
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.theming import WidgetTheme
from ui_theme.scheme import FloatHoverToneColour, MutedColour

from toad.client import platform as toad_platform
from toad.client.settings_panel import SettingsPanel
from toad.client.session_settings import SessionSettingsPanel
from toad.core.events import ConfigurationChanged
from toad.sourced_state import SourcedState, SourcedStateWording
from toad.qt.config_window import ToadConfigWindow
from toad.client.context_intent import ContextTreeIntent
from toad.client.menu_entry import MenuEntry
from toad.client.session_scope import NoConversationView
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_filter import SidebarFilter
from toad.client.sidebar_panels import ActionPropertiesPanel, ViewActionsPanel
from toad.qt.command_form import QtCommandForm
from toad.qt.context_panel import QtContextExplorer
from toad.qt.coordination_panel import QtCoordinationStatus
from toad.qt.menu import QtMenuRow, platform_input
from toad.qt.metrics import delete_layout_widgets
from toad.qt.plan_panel import QtPlan
from toad.qt.project_panel import QtProjectPanel
from toad.qt.sidebar_panel import QtPanelEntry, QtPanelMenu, QtSidebarPanelFrame, QtSidebarShell
from toad.qt.thread_comms_panel import QtThreadCommsPanel
from toad.thread_identity import SessionIdentity
from toad.thread_sidebar_declarations import CommsSidebarPanel, ThreadSidebarContents, ThreadSidebarPanel

__all__ = [
    "QtSettingsProperties",
    "QtViewActions",
    "ThreadSettingsPane",
]


def object_form(state: ObjectState, path: str = "",
                wording: PlaceholderWording = DEFAULT_WORDING) -> ParameterFormManager:
    """A state's form as OpenHCS draws it (the Config window's form), rooted at ``path``,
    an unset field worded by ``wording``. Every edit and reset goes to the state."""
    config = FormManagerConfig(
        scope_id=state.scope_id,
        color_scheme=WidgetTheme.from_optional(None).scheme,
        placeholder_wording=wording,
    )
    config.field_id = path
    return ParameterFormManager(state=state, config=config)


def sourced_form(state: SourcedState, path: str = "") -> ParameterFormManager:
    """A settings state's form whose labels each name where the value comes from, and whose
    unset fields preview the value they inherit; the state decides each write's scope."""
    return object_form(state, path, SourcedStateWording())


def finish_typing(form: QWidget | None) -> None:
    """Commit text still being typed into a form: its field loses focus, which is when each
    of OpenHCS's editors commits."""
    focused = QApplication.focusWidget()
    if form is not None and focused is not None and form.isAncestorOf(focused):
        focused.clearFocus()


class QtSessionProperties(SessionSettingsPanel, QWidget, metaclass=PyQtWidgetMeta):
    """The bound agent session's advertised settings as a settings-pane page, as Textual's
    `AgentProperties`: OpenHCS's form over what the agent advertised, each change sent back
    as the agent's own selection event. The page is rebuilt when the agent advertises again
    or the view binds another agent."""

    def __init__(self, view, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.view = view
        self._column = QVBoxLayout(self)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._form: ParameterFormManager | None = None
        self._state: ObjectState | None = None
        self._subscription = None
        self._unwatch = view.on_agent_binding_change(self._binding_changed)
        self._follow(view.agent_binding)
        self.build()

    def _follow(self, binding) -> None:
        if self._subscription is not None:
            self._subscription.close()
        self._subscription = binding.events.subscribe(ConfigurationChanged, self._advertised)

    def _binding_changed(self, _before, after) -> None:
        self._follow(after)
        self.build()

    def _advertised(self, _event, _subscription) -> None:
        self.build()

    def build(self) -> None:
        if self._state is not None:
            self._state.off_state_changed(self._selected)
        delete_layout_widgets(self._column)
        self._state = self.session_state(self.view.agent_binding.configuration)
        if not self._state.parameters:
            self._form = None
            empty = QLabel(self.empty_text, self)
            empty.setWordWrap(True)
            empty.setEnabled(False)
            self._column.addWidget(empty)
            self._column.addStretch(1)
            return
        self._form = object_form(self._state)
        self._column.addWidget(self._form, 1)
        self._state.on_state_changed(self._selected)

    def _selected(self, paths: set[str]) -> None:
        for event in self.selections(self._state, paths):
            self.view.publish_core(event)

    def finish(self) -> None:
        finish_typing(self._form)

    def release_page(self) -> None:
        if self._subscription is not None:
            self._subscription.close()
            self._subscription = None
        if self._state is not None:
            self._state.off_state_changed(self._selected)
        self._unwatch()
        self.deleteLater()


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


class QtSettingsProperties(SettingsPanel, QWidget, metaclass=PyQtWidgetMeta):
    """The Settings page in Qt: the scope selector, then each section of the chosen scope,
    each form drawn by OpenHCS's `ParameterFormManager` with the TUI's source line under each
    label. The page scrolls when it outgrows the sidebar."""

    def __init__(self, app, view, renderer, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.init_settings(app, view)
        self._renderer = renderer
        self._loaded = False
        self._alive = True
        self._tasks: set[asyncio.Task] = set()
        self._forms: list[ParameterFormManager] = []
        self._agent_hosts: list[QVBoxLayout] = []
        self._section: tuple[QtSidebarPanelFrame, QVBoxLayout, list] | None = None
        self._unbuilt: list[tuple[QtSidebarPanelFrame, QVBoxLayout, list]] = []
        self._config_window: ToadConfigWindow | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.scope_combo = QComboBox(self)
        self.scope_combo.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.scope_combo.setMinimumContentsLength(8)
        self.scope_combo.activated.connect(self._scope_activated)
        layout.addWidget(self.scope_combo)

        self.scroll = QScrollArea(self)
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.sections_body = QWidget()
        self.sections_layout = QVBoxLayout(self.sections_body)
        self.sections_layout.setContentsMargins(0, 0, 0, 0)
        self.sections_layout.addStretch(1)
        self.scroll.setWidget(self.sections_body)
        layout.addWidget(self.scroll, 1)
        self.show_page()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        if not self._loaded:
            self._loaded = True
            self._start_task(self.load_agent_settings())

    def _start_task(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _scope_activated(self, index: int) -> None:
        scope = self.scope_combo.itemData(index)
        if scope is not None:
            self.select_scope(scope)

    def settings_panel_alive(self) -> bool:
        return self._alive

    def schedule_settings_persist(self, coro) -> None:
        self._start_task(coro)

    def show_scopes(self, scopes, selected, *, choosable: bool) -> None:
        self.scope_combo.blockSignals(True)
        self.scope_combo.clear()
        for scope in scopes:
            self.scope_combo.addItem(scope.label, scope)
        self.scope_combo.setCurrentIndex(scopes.index(selected))
        self.scope_combo.blockSignals(False)
        self.scope_combo.setVisible(choosable)

    def clear_sections(self) -> None:
        self._forms, self._agent_hosts, self._unbuilt = [], [], []
        delete_layout_widgets(self.sections_layout, keep=1)

    def open_section(self, title: str) -> None:
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 0, 0, 0)
        frame = QtSidebarPanelFrame(self.section_spec(title), body, self.section_state,
                                    self.section_collapsed(title), self.sections_body)
        self.sections_layout.insertWidget(self.sections_layout.count() - 1, frame)
        self._section = (frame, layout, [])
        self._unbuilt.append(self._section)

    def draw_tree_part(self, field) -> None:
        self._section[2].append(partial(self.build_tree_part, field))

    def draw_agent_part(self) -> None:
        self._section[2].append(self.build_agent_part)

    def sections_drawn(self) -> None:
        """A section's forms are built when it first opens, at the width the page has then:
        built hidden, a form lays its rows out for a wide page and never narrows."""
        for section in self._unbuilt:
            frame = section[0]
            frame.collapse_changed.connect(partial(self.section_toggled, section))
            if not frame.is_collapsed():
                self.build_section(section)

    def section_toggled(self, section, collapsed: bool) -> None:
        if not collapsed and section in self._unbuilt:
            self.build_section(section)

    def build_section(self, section) -> None:
        self._unbuilt.remove(section)
        _frame, layout, builders = section
        for build in builders:
            layout.addWidget(build())

    def build_tree_part(self, field) -> QWidget:
        form = sourced_form(field.state, field.path.value)
        self._forms.append(form)
        return form

    def build_agent_part(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        self._agent_hosts.append(layout)
        self.fill_agent_part(layout)
        return host

    def fill_agent_part(self, layout: QVBoxLayout) -> None:
        state = self.agent_state()
        if state is None:
            label = QLabel(self.agent_text)
            label.setWordWrap(True)
            label.setEnabled(False)
            layout.addWidget(label)
            return
        window_button = QPushButton("Every scope in a window…")
        window_button.clicked.connect(self.open_config_window)
        layout.addWidget(window_button)
        form = sourced_form(state)
        self._forms.append(form)
        layout.addWidget(form)

    def agent_settings_changed(self) -> None:
        for layout in self._agent_hosts:
            replaced = {layout.itemAt(index).widget() for index in range(layout.count())}
            self._forms = [form for form in self._forms if form not in replaced]
            delete_layout_widgets(layout)
            self.fill_agent_part(layout)

    def open_config_window(self) -> ToadConfigWindow | None:
        """Open the full multi-scope OpenHCS-blueprint ``ConfigWindow`` over Core's chain."""
        if self._chain is None:
            return None
        if self._config_window is not None:
            self._config_window.close()
        window = ToadConfigWindow.for_agent_settings(self._chain, parent=self.window())
        self._config_window = window
        window.show()
        return window

    def finish(self) -> None:
        for form in self._forms:
            finish_typing(form)

    def release_page(self) -> None:
        self._alive = False
        if self._config_window is not None:
            self._config_window.close()
            self._config_window = None
        self.finish()
        for task in tuple(self._tasks):
            if not task.done():
                task.cancel()
        self._tasks.clear()
        self._forms = []
        self.close_agent_settings_chain()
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
        search = SidebarFilter()
        self.menu = QtPanelMenu(SidebarState())
        super().__init__(search, self.menu, app.action_keys, parent)
        self._coordination_status = QtCoordinationStatus(self.app, self)
        self._comms_panel = QtThreadCommsPanel(app, search, self)
        self._plan_panel = QtPlan(self)
        self._project_panel = QtProjectPanel(project_path, parent=self)
        # Shared per-thread context intents — survive widget retirement, as Textual's
        # `ContextSessionPanel.intents`.
        self._context_intents: dict[SessionIdentity, ContextTreeIntent] = {}
        self._context_panel = QtContextExplorer(app, self._context_intents, self)
        bodies = {panel.panel_type: panel for panel in (
            self._coordination_status, self._comms_panel, self._plan_panel,
            self._context_panel, self._project_panel)}
        # Each body is parented to this pane but no layout holds it until the menu adopts it
        # as a page; a shown child with no layout draws at the pane's top-left over the band
        # (the Project file tree did, on the phone). The menu shows a body when it adopts it.
        for body in bodies.values():
            body.setVisible(False)
        controls = {CommsSidebarPanel: (self._comms_panel.sort,)}
        # A family member with no Qt body is a missing port: building the pane fails on it.
        self._roster = tuple(
            QtPanelEntry.of(panel_type.panel_spec(), bodies[panel_type],
                            controls.get(panel_type, ()), type(bodies[panel_type]))
            for panel_type in ThreadSidebarPanel.members_with(ThreadSidebarPanel))
        self._view = NoConversationView()
        # The coordination revision the panels last read the bound view's thread at.
        self._shown_revision = None
        # The entries built for the bound view (its settings and actions), released when the
        # view changes; the roster panels follow every view.
        self._view_entries: tuple[QtPanelEntry, ...] = ()
        self._actions_task: asyncio.Task | None = None

    def bind(self, view) -> None:
        """Follow the view the tab now shows: a conversation, or the welcome, whose
        `NoConversationView` answers absent members. Every panel takes the view as it is,
        and the view's own settings follow the roster. The window binds on every layout pass
        (a drag lays out every frame) and on every observation update. The panels read the
        view's thread at the bus's coordination revision, so they are bound again only when
        either changed; the view's settings and actions are listed again only for a new view."""
        revision = self.app.coordination_access.revision
        if view is self._view and revision is self._shown_revision:
            return
        listed = view is self._view
        self._view, self._shown_revision = view, revision
        self._coordination_status.identity_changed(view.thread_identity)
        self._comms_panel.bind(view)
        self._plan_panel.bind(view)
        self._context_panel.bind(view)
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
        return QtPanelEntry(SettingsPanel.panel_spec,
                            partial(QtSettingsProperties, self.app, view, self.app.renderer),
                            (), SettingsPanel.panel_identity)

    def session_settings_entry(self, view) -> QtPanelEntry:
        return QtPanelEntry(SessionSettingsPanel.panel_spec, partial(QtSessionProperties, view), (),
                            SessionSettingsPanel.panel_identity)

    def present(self) -> None:
        self._comms_panel.present()
        self._context_panel.present()
