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
from collections.abc import Callable
from functools import partial
from pathlib import Path

from agent_comms.cli_support.cli_failures import CLI_FAILURES
from agent_comms.registry.agent_settings_wire import AgentSettingsScope

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from formbridge.forms.layout_constants import CURRENT_LAYOUT
from formbridge.forms.placeholder_wording import DEFAULT_WORDING, PlaceholderWording
from objectstate import ObjectState
from pyqt_reactive.forms.parameter_form_manager import FormManagerConfig, ParameterFormManager
from pyqt_reactive.forms.widget_creation_config import ResetButtonStyler
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.theming import ColorScheme, WidgetTheme
from pyqt_reactive.widgets.shared.clickable_help_components import GroupBoxWithHelp
from ui_theme.scheme import FloatHoverToneColour, ForegroundColour, MutedColour

from toad.client import platform as toad_platform
from toad.client.settings_panel import SettingsPanel
from toad.client.session_settings import SessionSettingsPanel
from toad.core.events import ConfigurationChanged
from toad.sourced_state import SourcedState, SourcedStateWording
from toad.client.context_intent import ContextTreeIntent
from toad.client.menu_entry import MenuEntry
from toad.client.session_scope import NoConversationView
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_filter import SidebarFilter
from toad.client.sidebar_panels import ActionPropertiesPanel, ViewActionsPanel
from toad.qt.command_form import QtCommandForm
from toad.qt.changes_panel import QtChangesPanel
from toad.qt.context_panel import QtContextExplorer
from toad.qt.terminal_panel import QtTerminalPanel
from toad.qt.menu import QtMenuRow, platform_input
from toad.qt.metrics import delete_layout_widgets
from toad.qt.plan_panel import QtPlan
from toad.qt.project_panel import QtProjectPanel
from toad.qt.scrolled_page import QtScrolledPage
from toad.qt.sidebar_panel import QtPanelEntry, QtPanelMenu, QtSidebarPanelFrame, QtSidebarShell
from toad.qt.thread_comms_panel import QtThreadCommsPanel
from toad.thread_identity import SessionIdentity
from toad.thread_sidebar_declarations import CommsSidebarPanel, ThreadSidebarContents, ThreadSidebarPanel

__all__ = [
    "QtSettingsProperties",
    "QtViewActions",
    "ThreadSettingsPane",
]


def _app_color_scheme(app, renderer=None) -> ColorScheme:
    """Resolve the active ``ColorScheme`` from the Qt app's theme manager or line renderer."""
    theme = getattr(app, "theme", None)
    if theme is not None and getattr(theme, "color_scheme", None) is not None:
        return theme.color_scheme
    scheme = getattr(renderer, "scheme", None)
    if scheme is not None:
        return ColorScheme.from_theme(scheme)
    return WidgetTheme.from_optional(None).scheme


def object_form(state: ObjectState, path: str = "",
                wording: PlaceholderWording = DEFAULT_WORDING,
                *, exclude_params: list[str] | None = None,
                scope_id: str | None = None,
                color_scheme: ColorScheme | None = None) -> ParameterFormManager:
    """A state's form drawn by OpenHCS's `ParameterFormManager`, rooted at ``path``,
    an unset field worded by ``wording``. Every edit and reset goes to the state."""
    config = FormManagerConfig(
        scope_id=state.scope_id if scope_id is None else scope_id,
        color_scheme=WidgetTheme.from_optional(color_scheme).scheme,
        placeholder_wording=wording,
        exclude_params=exclude_params,
        show_scope_border=False,
    )
    config.field_id = path
    return ParameterFormManager(state=state, config=config)


def sourced_form(state: SourcedState, path: str = "",
                 *, scope_id: str | None = None,
                 color_scheme: ColorScheme | None = None) -> ParameterFormManager:
    """A settings state's form whose labels each name where the value comes from, and whose
    unset fields preview the value they inherit; fields not admitted by this scope are omitted."""
    visual_scope = getattr(state, "visual_scope_id", state.scope_id) if scope_id is None else scope_id
    return object_form(state, path, SourcedStateWording(),
                       exclude_params=state.excluded_fields(path) or None,
                       scope_id=visual_scope,
                       color_scheme=color_scheme)


def finish_typing(form: QWidget | None) -> None:
    """Commit text still being typed into a form: its field loses focus, which is when each
    of OpenHCS's editors commits."""
    focused = QApplication.focusWidget()
    if form is not None and focused is not None and form.isAncestorOf(focused):
        focused.clearFocus()


class QtSessionProperties(SessionSettingsPanel, QtScrolledPage, metaclass=PyQtWidgetMeta):
    """The bound agent session's advertised settings as a settings-pane page, as Textual's
    `AgentProperties`: OpenHCS's form over what the agent advertised, each change sent back
    as the agent's own selection event, the page scrolling as one (`QtScrolledPage`). The
    page is rebuilt when the agent advertises again or the view binds another agent."""

    def __init__(self, view, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.view = view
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
        delete_layout_widgets(self.column)
        self._state = self.session_state(self.view.agent_binding.configuration)
        if not self._state.parameters:
            self._form = None
            empty = QLabel(self.empty_text, self.widget())
            empty.setWordWrap(True)
            empty.setEnabled(False)
            self.column.addWidget(empty)
            self.column.addStretch(1)
            return
        self._form = object_form(
            self._state,
            color_scheme=_app_color_scheme(getattr(self.view, "app", None)),
        )
        self.column.addWidget(self._form, 1)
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


class QtSettingsProperties(SettingsPanel, QtScrolledPage, metaclass=PyQtWidgetMeta):
    """The Settings page in Qt: this object's scope header, then each section of that
    object's scope following the active theme without scope border chrome. The whole page
    scrolls as one (`QtScrolledPage`)."""

    def __init__(self, app, view, renderer, parent: QWidget | None = None,
                 *, scope: AgentSettingsScope | None = None) -> None:
        super().__init__(parent)
        self.init_settings(app, view, scope=scope)
        self._renderer = renderer
        self._loaded = False
        self._alive = True
        self._tasks: set[asyncio.Task] = set()
        self._forms: list[ParameterFormManager] = []
        self._agent_hosts: list[QVBoxLayout] = []
        self._section: tuple[QtSidebarPanelFrame, QVBoxLayout, list, list] | None = None
        self._unbuilt: list[tuple[QtSidebarPanelFrame, QVBoxLayout, list, list]] = []

        self.column.setSpacing(6)
        self.scope_header = QLabel(self.widget())
        self.scope_header.setObjectName("toad-settings-scope-header")
        self.column.addWidget(self.scope_header)
        self.sections_layout = QVBoxLayout()
        self.sections_layout.setContentsMargins(0, 0, 0, 0)
        self.sections_layout.setSpacing(6)
        self.sections_layout.addStretch(1)
        self.column.addLayout(self.sections_layout, 1)
        self._page_ready = False
        if self._renderer is not None:
            self._renderer.themed(self, self._on_theme_changed)
        self.show_page()
        self._page_ready = True

    def _color_scheme(self) -> ColorScheme:
        return _app_color_scheme(self._settings_app, self._renderer)

    def _on_theme_changed(self) -> None:
        if self._renderer is not None:
            fg = self._renderer.theme(ForegroundColour)
            self.scope_header.setStyleSheet(
                f"#toad-settings-scope-header {{ color: {fg}; font-weight: bold; }}"
            )
        else:
            self.scope_header.setStyleSheet("#toad-settings-scope-header { font-weight: bold; }")
        if self._page_ready and self._alive:
            self.finish()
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

    def settings_panel_alive(self) -> bool:
        return self._alive

    def schedule_settings_persist(self, coro) -> None:
        self._start_task(coro)

    def show_scope(self, scope: AgentSettingsScope) -> None:
        self.scope_header.setText(scope.label)

    def clear_sections(self) -> None:
        self._forms, self._agent_hosts, self._unbuilt = [], [], []
        delete_layout_widgets(self.sections_layout, keep=1)

    def _make_reset_all_button(self, label: str, callback, parent: QWidget | None = None) -> QPushButton:
        button = QPushButton("Reset All", parent)
        button.setMaximumWidth(80)
        button.setFixedHeight(CURRENT_LAYOUT.button_height)
        button.setToolTip(f"Reset all parameters in {label} to defaults")
        ResetButtonStyler.apply(button, self._color_scheme())
        button.clicked.connect(lambda _checked=False: callback())
        return button

    def open_section(self, title: str) -> None:
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(6)
        resetters: list = []
        reset_all = self._make_reset_all_button(
            title, partial(self._reset_section, resetters), self.widget()
        )
        frame = QtSidebarPanelFrame(
            self.section_spec(title), body, self.section_state,
            self.section_collapsed(title), self.widget(),
            header_controls=(reset_all,),
        )
        if self._renderer is not None:
            self._renderer.themed(frame, partial(frame.paint_theme, self._renderer))
        self.sections_layout.insertWidget(self.sections_layout.count() - 1, frame)
        self._section = (frame, layout, [], resetters)
        self._unbuilt.append(self._section)

    def _reset_section(self, resetters: list) -> None:
        self.finish()
        for reset in resetters:
            reset()

    def _reset_tree_field(self, field) -> None:
        state = field.state
        prefix = f"{field.path.value}."
        for leaf in state.parameter_structure.leaf_paths():
            if (leaf.value == field.path.value or leaf.value.startswith(prefix)) and state.admits(leaf.value):
                state.reset_parameter(leaf.value)

    def _reset_agent_groups(self) -> None:
        state = self.agent_state()
        if state is None:
            return
        for group in self.agent_groups():
            prefix = f"{group.path.value}."
            for leaf in state.parameter_structure.leaf_paths():
                if leaf.value == group.path.value or leaf.value.startswith(prefix):
                    state.reset_parameter(leaf.value)

    def draw_tree_part(self, field) -> None:
        self._section[2].append(partial(self.build_tree_part, field))
        self._section[3].append(partial(self._reset_tree_field, field))

    def draw_agent_part(self) -> None:
        self._section[2].append(self.build_agent_part)
        self._section[3].append(self._reset_agent_groups)

    def sections_drawn(self) -> None:
        """A section's forms are built when it first opens, at the width the page has then:
        built hidden, a form lays its rows out for a wide page and never narrows."""
        for section in tuple(self._unbuilt):
            frame = section[0]
            frame.collapse_changed.connect(partial(self.section_toggled, section))
            if not frame.is_collapsed():
                self.build_section(section)

    def section_toggled(self, section, collapsed: bool) -> None:
        if not collapsed and section in self._unbuilt:
            self.build_section(section)

    def build_section(self, section) -> None:
        self._unbuilt.remove(section)
        _frame, layout, builders, _resetters = section
        for build in builders:
            layout.addWidget(build())

    def build_tree_part(self, field) -> QWidget:
        form = sourced_form(
            field.state,
            field.path.value,
            scope_id=self._selected.scope_id,
            color_scheme=self._color_scheme(),
        )
        self._forms.append(form)
        return form

    def build_agent_part(self) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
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
        color_scheme = self._color_scheme()
        for group in self.agent_groups():
            group_box = GroupBoxWithHelp(
                group.label,
                help_target=group.owner_type,
                color_scheme=color_scheme,
            )
            form = sourced_form(
                state,
                group.path.value,
                scope_id=self._selected.scope_id,
                color_scheme=color_scheme,
            )
            self._forms.append(form)
            reset_all = self._make_reset_all_button(group.label, form.reset_all_parameters, group_box)
            group_box.addResetAllTitleWidget(reset_all)
            group_box.content_layout.addWidget(form)
            layout.addWidget(group_box)

    def agent_settings_changed(self) -> None:
        for layout in self._agent_hosts:
            replaced = [layout.itemAt(index).widget() for index in range(layout.count())]
            self._forms = [
                form for form in self._forms
                if not any(widget is not None and (form is widget or widget.isAncestorOf(form))
                           for widget in replaced)
            ]
            delete_layout_widgets(layout)
            self.fill_agent_part(layout)

    def finish(self) -> None:
        for form in self._forms:
            finish_typing(form)

    def release_page(self) -> None:
        self._alive = False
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
        self._search = SidebarFilter()
        self._project_path = project_path
        # Shared per-thread context intents — survive widget retirement, as Textual's
        # `ContextSessionPanel.intents`.
        self._context_intents: dict[SessionIdentity, ContextTreeIntent] = {}
        self._view = NoConversationView()
        # The coordination revision the panels last read the bound view's thread at.
        self._shown_revision = None
        # The entries built for the bound view (its settings and actions), released when the
        # view changes; the roster panels follow every view.
        self._view_entries: tuple[QtPanelEntry, ...] = ()
        self._actions_task: asyncio.Task | None = None
        self.menu = QtPanelMenu(SidebarState())
        super().__init__(self._search, self.menu, app.action_keys, parent)

        # Build each roster panel lazily on first access so app startup and collapsed-sidebar
        # tab switches never construct or lay out six hidden panel trees.
        builders: dict[type[ThreadSidebarPanel], tuple[type[QWidget], Callable[[], QWidget], Callable[[QWidget], tuple[QWidget, ...]] | None]] = {
            panel_cls.panel_type: (panel_cls, builder, controls_of)
            for panel_cls, builder, controls_of in (
                (QtThreadCommsPanel, self._build_comms_panel, lambda panel: (panel.sort,)),
                (QtPlan, self._build_plan_panel, None),
                (QtProjectPanel, self._build_project_panel, None),
                (QtChangesPanel, self._build_changes_panel, None),
                (QtTerminalPanel, self._build_terminal_panel, None),
                (QtContextExplorer, self._build_context_panel, None),
            )
        }
        # A family member with no Qt body is a missing port: building the pane fails on it.
        self._roster_by_type: dict[type[ThreadSidebarPanel], QtPanelEntry] = {}
        roster: list[QtPanelEntry] = []
        for panel_type in ThreadSidebarPanel.members_with(ThreadSidebarPanel):
            widget_cls, builder, controls_of = builders[panel_type]
            entry = QtPanelEntry(panel_type.panel_spec(), builder, (), widget_cls, controls_of=controls_of)
            self._roster_by_type[panel_type] = entry
            roster.append(entry)
        self._roster = tuple(roster)

    def _build_comms_panel(self) -> QtThreadCommsPanel:
        panel = QtThreadCommsPanel(self.app, self._search, self)
        panel.setVisible(False)
        panel.bind(self._view)
        return panel

    def _build_plan_panel(self) -> QtPlan:
        panel = QtPlan(self)
        panel.setVisible(False)
        panel.bind(self._view)
        return panel

    def _build_project_panel(self) -> QtProjectPanel:
        path = (self._view.view_project() or self.app.project_dir).path
        panel = QtProjectPanel(path, parent=self)
        panel.setVisible(False)
        return panel

    def _build_changes_panel(self) -> QtChangesPanel:
        panel = QtChangesPanel(self.app, self)
        panel.setVisible(False)
        panel.bind(self._view)
        return panel

    def _build_terminal_panel(self) -> QtTerminalPanel:
        panel = QtTerminalPanel(self.app, self)
        panel.setVisible(False)
        panel.bind(self._view)
        return panel

    def _build_context_panel(self) -> QtContextExplorer:
        panel = QtContextExplorer(self.app, self._context_intents, self)
        panel.setVisible(False)
        panel.bind(self._view)
        return panel

    @property
    def _comms_panel(self) -> QtThreadCommsPanel:
        return self._roster_by_type[QtThreadCommsPanel.panel_type].widget

    @property
    def _plan_panel(self) -> QtPlan:
        return self._roster_by_type[QtPlan.panel_type].widget

    @property
    def _project_panel(self) -> QtProjectPanel:
        return self._roster_by_type[QtProjectPanel.panel_type].widget

    @property
    def _changes_panel(self) -> QtChangesPanel:
        return self._roster_by_type[QtChangesPanel.panel_type].widget

    @property
    def _terminal_panel(self) -> QtTerminalPanel:
        return self._roster_by_type[QtTerminalPanel.panel_type].widget

    @property
    def _context_panel(self) -> QtContextExplorer:
        return self._roster_by_type[QtContextExplorer.panel_type].widget

    def show_project(self, path: Path) -> None:
        self._project_path = path
        entry = self._roster_by_type[QtProjectPanel.panel_type]
        if entry.built():
            entry.widget.show_project(path)

    def bind(self, view) -> None:
        """Follow the view the tab now shows: a conversation, or the welcome, whose
        `NoConversationView` answers absent members. Only already-realized panels bind here;
        unrealized panels bind when first shown (`_build_*_panel`). The window binds on every
        layout pass and observation update, so we skip when neither view nor revision changed."""
        revision = self.app.coordination_access.revision
        if view is self._view and revision is self._shown_revision:
            return
        listed = view is self._view
        self._view, self._shown_revision = view, revision
        for panel_cls in (
            QtThreadCommsPanel,
            QtPlan,
            QtChangesPanel,
            QtTerminalPanel,
            QtContextExplorer,
        ):
            entry = self._roster_by_type[panel_cls.panel_type]
            if entry.built():
                entry.widget.bind(view)
        project_entry = self._roster_by_type[QtProjectPanel.panel_type]
        if project_entry.built():
            project_entry.widget.show_project((view.view_project() or self.app.project_dir).path)
        if listed:
            return
        self._release_view_entries()
        # Keep the menu unbuilt while bound to the empty welcome placeholder (collapsed sidebar)
        # so startup and collapsed-sidebar tab switches never construct Comms/Settings widgets.
        if isinstance(view, NoConversationView):
            return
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
        for panel_cls in (QtThreadCommsPanel, QtChangesPanel, QtContextExplorer):
            entry = self._roster_by_type[panel_cls.panel_type]
            if entry.built():
                entry.widget.present()
