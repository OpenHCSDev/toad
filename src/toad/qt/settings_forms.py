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
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QLineEdit,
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
from toad.client.settings_panel import SettingsPanel, SettingsSection
from toad.client.sidebar_filter import SidebarSearchField
from toad.core.events import ConfigurationChanged
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import delete_layout_widgets
from toad.qt.placement import DeferredQtPanel
from toad.qt.scrolled_page import QtScrolledPage
from toad.qt.sidebar_panel import QtSidebarPanelFrame
from toad.sourced_state import SourcedState, SourcedStateWording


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
    visual_scope = state.visual_scope_id if scope_id is None else scope_id
    return object_form(state, path, SourcedStateWording(),
                       exclude_params=state.excluded_fields(path) or None,
                       scope_id=visual_scope,
                       color_scheme=color_scheme)


def finish_typing(form: QWidget) -> None:
    """Commit text still being typed into a form: its field loses focus, which is when each
    of OpenHCS's editors commits."""
    focused = QApplication.focusWidget()
    if focused is not None and form.isAncestorOf(focused):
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
            color_scheme=self.view.app.theme.color_scheme,
        )
        self.column.addWidget(self._form, 1)
        self._state.on_state_changed(self._selected)

    def _selected(self, paths: set[str]) -> None:
        for event in self.selections(self._state, paths):
            self.view.publish_core(event)

    def finish(self) -> None:
        if self._form is not None:
            finish_typing(self._form)

    def release_page(self) -> None:
        if self._subscription is not None:
            self._subscription.close()
            self._subscription = None
        if self._state is not None:
            self._state.off_state_changed(self._selected)
        self._unwatch()
        self.deleteLater()


class QtConfiguredRuleSources(QLabel):
    """The read-only configured-file preview inside Core's settings, not an editable form."""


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
        self._agent_hosts: list[tuple[QVBoxLayout, list[ParameterFormManager], list[tuple[GroupBoxWithHelp, object, ParameterFormManager]]]] = []
        self._section: tuple[QtSidebarPanelFrame, SettingsSection, QVBoxLayout, list, list[ParameterFormManager], list[tuple[GroupBoxWithHelp, object, ParameterFormManager]]] | None = None
        self._sections: list[tuple[QtSidebarPanelFrame, SettingsSection, QVBoxLayout, list, list[ParameterFormManager], list[tuple[GroupBoxWithHelp, object, ParameterFormManager]]]] = []
        self._unbuilt: list[tuple[QtSidebarPanelFrame, SettingsSection, QVBoxLayout, list, list[ParameterFormManager], list[tuple[GroupBoxWithHelp, object, ParameterFormManager]]]] = []

        self.column.setSpacing(6)
        self.scope_header = QLabel(self.widget())
        self.scope_header.setObjectName("toad-settings-scope-header")
        self.column.addWidget(self.scope_header)
        self.search = QLineEdit(self.widget())
        self.search.setObjectName("toad-settings-search")
        self.search.setPlaceholderText(self.search_placeholder)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_sections)
        self.column.addWidget(self.search)
        self.sections_layout = QVBoxLayout()
        self.sections_layout.setContentsMargins(0, 0, 0, 0)
        self.sections_layout.setSpacing(6)
        self.sections_layout.addStretch(1)
        self.column.addLayout(self.sections_layout, 1)
        self._page_ready = False
        if self._renderer is not None:
            self._renderer.themed(self, self._on_theme_changed)
        self.start_editing()
        self.show_page()
        self._page_ready = True

    def _color_scheme(self) -> ColorScheme:
        if self._settings_app is not None:
            return self._settings_app.theme.color_scheme
        if self._renderer is not None:
            return ColorScheme.from_theme(self._renderer.scheme)
        return WidgetTheme.from_optional(None).scheme

    def _on_theme_changed(self) -> None:
        if self._renderer is not None:
            fg = self._renderer.theme(ForegroundColour)
            self.scope_header.setStyleSheet(
                f"#toad-settings-scope-header {{ color: {fg}; font-weight: bold; }}"
            )
            bg = self._renderer.theme(SidebarSearchField.search_background_colour)
            search_fg = self._renderer.theme(SidebarSearchField.search_foreground_colour)
            placeholder = self._renderer.theme(SidebarSearchField.search_placeholder_colour)
            border = self._renderer.theme(SidebarSearchField.search_border_colour)
            focus_border = self._renderer.theme(SidebarSearchField.search_focus_border_colour)
            palette = self.search.palette()
            palette.setColor(QPalette.ColorRole.PlaceholderText, QColor(placeholder))
            self.search.setPalette(palette)
            QtLineRenderer.apply_sheet(
                self.search,
                f"QLineEdit#toad-settings-search {{"
                f" background-color: {bg}; color: {search_fg}; placeholder-text-color: {placeholder};"
                f" border: 1px solid {border}; border-radius: 2px; padding: 3px 6px; }}"
                f"QLineEdit#toad-settings-search:focus {{ border: 1px solid {focus_border}; }}",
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

    def set_settings_enabled(self, enabled: bool) -> None:
        self.setEnabled(enabled)

    def schedule_settings_persist(self, coro) -> None:
        self._start_task(coro)

    def restore_settings_fields(self, state, paths: set[str]) -> None:
        for form in self._forms:
            if form.state is state:
                form.chrome_sync.refresh_widgets_from_state(paths)

    def show_scope(self, scope: AgentSettingsScope) -> None:
        self.scope_header.setText(scope.label)

    def clear_sections(self) -> None:
        self._forms, self._agent_hosts, self._sections, self._unbuilt = [], [], [], []
        self._section = None
        delete_layout_widgets(self.sections_layout, keep=1)

    def _make_reset_all_button(self, label: str, callback, parent: QWidget | None = None) -> QPushButton:
        button = QPushButton(self.reset_all_label, parent)
        button.setMaximumWidth(80)
        button.setFixedHeight(CURRENT_LAYOUT.button_height)
        button.setToolTip(self.reset_all_tooltip(label))
        ResetButtonStyler.apply(button, self._color_scheme())
        button.clicked.connect(lambda _checked=False: callback())
        return button

    def open_section(self, section: SettingsSection, *, index: int = 0) -> None:
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(0, 4, 0, 0)
        layout.setSpacing(6)
        reset_all = self._make_reset_all_button(
            section.title, partial(self.reset_section, section), self.widget()
        )
        frame = QtSidebarPanelFrame(
            self.section_spec(section.title, index=index),
            body,
            self.section_state,
            self.section_collapsed(section.title, index=index),
            self.widget(),
            header_controls=(reset_all,),
        )
        if self._renderer is not None:
            self._renderer.themed(frame, partial(frame.paint_theme, self._renderer))
        self.sections_layout.insertWidget(self.sections_layout.count() - 1, frame)
        entry = (frame, section, layout, [], [], [])
        self._section = entry
        self._sections.append(entry)
        self._unbuilt.append(entry)

    def draw_tree_part(self, field) -> None:
        entry = self._section
        entry[3].append(partial(self.build_tree_part, entry, field))

    def draw_agent_part(self) -> None:
        entry = self._section
        entry[3].append(partial(self.build_agent_part, entry))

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
            if self.filter_term:
                self._apply_entry_filter(section, self.filter_term)

    def build_section(self, section) -> None:
        self._unbuilt.remove(section)
        _frame, _declared, layout, builders, _forms, _agent_boxes = section
        for build in builders:
            layout.addWidget(build())

    def _register_form_filter_hook(self, entry, form: ParameterFormManager) -> None:
        form.register_form_build_completion_callback(
            partial(self._on_form_build_completed, entry, form)
        )

    def _on_form_build_completed(self, entry, form: ParameterFormManager) -> None:
        if self._alive and self.filter_term and form in self._forms:
            self._apply_entry_filter(entry, self.filter_term)

    def build_tree_part(self, entry, field) -> QWidget:
        form = sourced_form(
            field.state,
            field.path.value,
            scope_id=self._selected.scope_id,
            color_scheme=self._color_scheme(),
        )
        self._forms.append(form)
        entry[4].append(form)
        self._register_form_filter_hook(entry, form)
        return form

    def build_agent_part(self, entry) -> QWidget:
        host = QWidget()
        layout = QVBoxLayout(host)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self._agent_hosts.append((layout, entry[4], entry[5]))
        self.fill_agent_part(entry, layout, entry[4], entry[5])
        return host

    def fill_agent_part(self, entry, layout: QVBoxLayout, section_forms: list, agent_boxes: list) -> None:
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
            section_forms.append(form)
            agent_boxes.append((group_box, group, form))
            self._register_form_filter_hook(entry, form)
            reset_all = self._make_reset_all_button(
                group.label, partial(self.reset_agent_group, group), group_box
            )
            group_box.addResetAllTitleWidget(reset_all)
            group_box.content_layout.addWidget(form)
            layout.addWidget(group_box)
        sources = QtConfiguredRuleSources(self.rule_sources_text, layout.parentWidget())
        sources.setTextFormat(Qt.TextFormat.PlainText)
        sources.setWordWrap(True)
        sources.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        sources.setVisible(self.rule_sources_match(self.filter_term))
        layout.addWidget(sources)

    def _filter_qt_form(self, form: ParameterFormManager, term: str) -> bool:
        matched = False
        form_widget = form._form_widget
        for param_name, widget in form.widgets.items():
            full_path = f"{form.field_id}.{param_name}" if form.field_id else param_name
            field_ok = self.field_matches(form.state.field(full_path), term)
            row = widget
            while row is not None and row.parentWidget() is not form_widget:
                row = row.parentWidget()
            if row is not None:
                row.setVisible(field_ok)
            if field_ok:
                matched = True
        for child in form.nested_managers.values():
            child_ok = self._filter_qt_form(child, term)
            child.setVisible(child_ok)
            if child_ok:
                matched = True
        return matched

    def _apply_entry_filter(self, entry, term: str) -> None:
        frame, declared, _layout, _builders, section_forms, agent_boxes = entry
        if not term:
            frame.setVisible(True)
            for form in section_forms:
                self._filter_qt_form(form, "")
            for group_box, _group, _form in agent_boxes:
                group_box.setVisible(True)
            for sources in frame.findChildren(QtConfiguredRuleSources):
                sources.setVisible(True)
            frame.present()
            return

        if not self.section_matches(declared, term):
            frame.setVisible(False)
            return

        if entry in self._unbuilt:
            self.build_section(entry)
        title_matched = term in declared.title.lower()
        form_term = "" if title_matched else term
        for sources in frame.findChildren(QtConfiguredRuleSources):
            sources.setVisible(self.rule_sources_match(form_term))
        agent_form_ids = {id(form) for _box, _group, form in agent_boxes}
        for form in section_forms:
            if id(form) not in agent_form_ids:
                self._filter_qt_form(form, form_term)
        for group_box, group, form in agent_boxes:
            group_ok = title_matched or self.group_matches(group, term)
            group_box.setVisible(group_ok)
            if group_ok:
                self._filter_qt_form(form, "" if (title_matched or self.field_matches(group, term)) else term)
        frame.setVisible(True)
        frame.set_collapsed_view(False)

    def apply_section_filter(self, term: str) -> None:
        for entry in self._sections:
            self._apply_entry_filter(entry, term)

    def rebuild_agent_part(self) -> None:
        for layout, section_forms, agent_boxes in self._agent_hosts:
            entry = next(item for item in self._sections if item[4] is section_forms)
            replaced_forms = {form for _box, _group, form in agent_boxes}
            self._forms = [form for form in self._forms if form not in replaced_forms]
            section_forms[:] = [form for form in section_forms if form not in replaced_forms]
            agent_boxes.clear()
            delete_layout_widgets(layout)
            self.fill_agent_part(entry, layout, section_forms, agent_boxes)

    def finish(self) -> None:
        for form in self._forms:
            finish_typing(form)

    def release_page(self) -> None:
        self._alive = False
        self.release_settings_binding()
        self.stop_editing()
        self.finish()
        for task in tuple(self._tasks):
            if not task.done():
                task.cancel()
        self._tasks.clear()
        self._forms = []
        self._sections = []
        self._unbuilt = []
        self._agent_hosts = []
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
