"""Qt settings and session property forms backed by ``ParameterFormManager``.

Kept separate from ``toad.qt.placement`` so heavy form-generation dependencies
(``pyqt_reactive.forms.parameter_form_manager`` and ``magicgui``) stay off
client cold start and load on demand via ``DeferredQtPanel`` discovery when a
settings or session-properties page first opens.
"""

from __future__ import annotations

import asyncio
from functools import partial

from agent_comms.registry.agent_settings_wire import AgentSettingsScope
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QPushButton,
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
from ui_theme.scheme import ForegroundColour

from toad.client.session_settings import SessionSettingsPanel
from toad.client.settings_panel import SettingsPanel
from toad.core.events import ConfigurationChanged
from toad.qt.metrics import delete_layout_widgets
from toad.qt.placement import DeferredQtPanel
from toad.qt.scrolled_page import QtScrolledPage
from toad.qt.sidebar_panel import QtSidebarPanelFrame
from toad.sourced_state import SourcedState, SourcedStateWording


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


class SettingsPropertiesDeferredQtPanel(DeferredQtPanel):
    @classmethod
    def build(cls, app, view, renderer) -> QWidget:
        return QtSettingsProperties(app, view, renderer)


class SessionPropertiesDeferredQtPanel(DeferredQtPanel):
    @classmethod
    def build(cls, view) -> QWidget:
        return QtSessionProperties(view)
