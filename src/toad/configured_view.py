"""A viewed object's state and its two presentations, inherited by files and conversations."""
from collections import ChainMap
from functools import cached_property, partial
from agent_comms.registry.agent_settings_wire import AgentSettingsScope
from formbridge.forms.declared_fields import DeclaredField
from metaclass_registry.mro_dispatch import handles
from textual import containers, events, on, work
from textual._callback import invoke
from textual.geometry import Region
from textual.widget import Widget
from textual.widgets import Input, OptionList, Select, Static
from textual.widgets.select import NoBlankChoiceSelect
from toad.client.session_settings import SessionSettingsPanel
from toad.client.settings_panel import SettingsPanel, SettingsSection as DeclaredSettingsSection
from toad.core.events import ConfigurationChanged, CoordinationObserved
from toad.core_event_carrier import CoreEventReceiver
from toad.forms.form_view import ValueView
from toad.forms.object_configuration import (
    ObjectFieldView,
    ObjectGroupView,
    ResetAllButton,
    SectionFormView,
)
from toad.native_style import FillHeight
from toad.screens.modal import DismissibleScreen, ModalPanel
from toad.forms.presentation import FormInput, FormModal
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_panels import ActionPropertiesPanel, ViewActionsPanel
from toad.settings_scope import ViewSettingsScope
from toad.client.command_draft import FinishesForm
from toad.widgets.acting_button import DismissButton
from toad.widgets.comms_command_dialog import InlineCommandForm
from toad.widgets.comms_menu import ActionMenu, ContextMenuItem
from toad.widgets.model_switcher import SessionForm
from toad.widgets.side_bar import (
    SideBar,
    SideBarCollapsible,
    SidebarPanelWidget,
    ThreadSidebar,
)
from toad.widgets.sidebar_viewport import SidebarHeader


class FormSidebarPanel(FinishesForm, FillHeight, SidebarPanelWidget):
    """A sidebar panel backed by a form whose pending edits finish with the panel."""


class AgentProperties(SessionSettingsPanel, CoreEventReceiver, FormSidebarPanel):
    """The selected native session's advertisements, using its original writer."""

    def __init__(self, view):
        super().__init__()
        self.view = view
        self.listen(events.Mount, self.follow_binding)

    @classmethod
    def panel(cls, view):
        spec = cls.panel_spec
        return SideBar.Panel(title=spec.title, widget=cls(view), id=spec.id, flex=spec.flex)

    def compose(self):
        self.form = SessionForm.for_prompt(self.view.conversation.prompt)
        if not self.form.values:
            yield Static(self.empty_text, markup=False)
        yield self.form

    def follow_binding(self):
        self.watch(self.view.conversation, "agent_binding", self.binding_changed)

    def binding_changed(self, old, new):
        self.retire_core_observations(old.events)
        self.observe_core(new.events)
        self.configuration_changed()

    @handles(ConfigurationChanged)
    def configuration_changed(self):
        if self.is_mounted:
            self.rebuild_form()

    @work(exclusive=True, group="agent-settings")
    async def rebuild_form(self):
        await self.recompose()


class ActionProperties(ActionPropertiesPanel, InlineCommandForm, SidebarPanelWidget):
    """The original backend operation form, using its original target writer."""

    def __init__(self, context, definition, fields):
        self.context = context
        super().__init__(definition, context.title, fields, context.observed.core)

    def request_configuration_refresh(self) -> None:
        self.post_message(self.ConfigurationRefreshRequested())


class ViewActions(ViewActionsPanel, CoreEventReceiver, FillHeight, SidebarPanelWidget):
    """The viewed object's right-click options inside the view settings bar, rendering the
    exact `MenuEntry` list from `ViewSettingsOwner.view_menu_entries`."""

    def __init__(self, view) -> None:
        super().__init__()
        self.view = view
        self._options = OptionList()

    def compose(self):
        yield self._options

    @on(events.Mount)
    def follow_actions(self) -> None:
        self.observe_core(self.app.coordination_access.events)
        self.load_actions()

    @handles(CoordinationObserved)
    def load_actions(self) -> None:
        self.run_worker(self._refresh(), group="view-actions", exclusive=True)

    def sidebar_visibility_changed(self) -> None:
        if self.is_mounted:
            self.load_actions()

    async def _refresh(self) -> None:
        entries = await self.menu_entries_for(self.view)
        if not self.is_mounted:
            return
        self._options.clear_options()
        self._options.add_options(ContextMenuItem(entry.run, entry.label) for entry in entries)

    @on(OptionList.OptionSelected)
    async def option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        action = event.option.action  # type: ignore[attr-defined]
        if action is not None:
            await invoke(action)


class SettingsSection(SideBarCollapsible):
    """One section of the Settings page: whether it is open is the page's to keep."""

    header_row_type = SidebarHeader

    def __init__(
        self,
        *children: Widget,
        title: str,
        collapsed: bool,
        header_control: Widget | None = None,
    ) -> None:
        self._filtering = False
        super().__init__(
            *children,
            title=title,
            collapsed=collapsed,
            header_control=header_control,
        )

    @property
    def panel_state(self):
        return self.query_ancestor(SettingsProperties).section_state

    def watch_collapsed(self, collapsed: bool) -> None:
        if not self._filtering:
            super().watch_collapsed(collapsed)

    def show_filtered(self, *, visible: bool, force_expanded: bool, saved_collapsed: bool) -> None:
        self.display = visible
        self._filtering = True
        try:
            self.collapsed = False if (visible and force_expanded) else saved_collapsed
        finally:
            self._filtering = False


class ConfiguredRuleSources(Static):
    """The read-only configured-file preview inside Core's settings, not an editable form."""


class SettingsProperties(SettingsPanel, FillHeight, SidebarPanelWidget):
    """The Settings page in Textual: this scope's header, live search, then each section of
    that scope as a collapsible holding its forms and Reset All control."""

    def __init__(
        self,
        view=None,
        *,
        app=None,
        scope: AgentSettingsScope | None = None,
    ) -> None:
        super().__init__()
        owner_app = view.app if view is not None else app
        self.init_settings(owner_app, view, scope=scope)
        self._scope_header = Static("", markup=False)
        self.search = FormInput(placeholder=self.search_placeholder)
        self.search.listen(Input.Changed, self._searched)
        self._sections = containers.VerticalScroll()
        self._drawn: list[tuple[DeclaredSettingsSection, int, list[Widget], list[SectionFormView]]] = []
        self._section_entries: list[tuple[SettingsSection, DeclaredSettingsSection, int, list[SectionFormView]]] = []
        self._forms: list[SectionFormView] = []
        self._agent_hosts: list[tuple[containers.VerticalGroup, list[SectionFormView], list[SectionFormView]]] = []
        self.show_page()

    def compose(self):
        yield self._scope_header
        yield self.search
        with self._sections:
            yield from (widget for widget, _section, _index, _forms in self._section_entries)

    @property
    def values(self) -> ChainMap[str, ValueView]:
        """Every single-value view across every section on this page, by dotted path."""
        return ChainMap(*(form.values for form in self._forms))

    def _searched(self, message: Input.Changed) -> None:
        message.stop()
        self.filter_sections(message.value)

    @on(events.Mount)
    def open_page(self) -> None:
        self.start_editing()
        self.run_worker(self.load_agent_settings(), group="settings-load", exclusive=True)

    @on(events.Unmount)
    def stop_settings(self) -> None:
        self.stop_editing()
        for group in ("settings-load", "settings-save"):
            self.workers.cancel_group(self, group)
        self.close_agent_settings_chain()

    def settings_panel_alive(self) -> bool:
        return self.is_mounted

    def configuration_rebound(self) -> None:
        if self.is_mounted:
            super().configuration_rebound()
        else:
            # Sidebar entries exist before their pages are first mounted.
            self.refresh_settings_binding()
            self.show_page()
            self.set_settings_enabled(True)

    def set_settings_enabled(self, enabled: bool) -> None:
        self.disabled = not enabled

    async def unmount_settings_sections(self) -> None:
        await self._sections.remove_children()

    async def mount_settings_sections(self) -> None:
        await self._sections.mount(*(widget for widget, _section, _index, _forms in self._section_entries))

    def schedule_settings_persist(self, coro) -> None:
        self.run_worker(coro, group="settings-save", exclusive=False)

    def show_scope(self, scope: AgentSettingsScope) -> None:
        self._scope_header.update(scope.label)

    def clear_sections(self) -> None:
        self._drawn, self._section_entries, self._forms, self._agent_hosts = [], [], [], []
        if self._sections.is_mounted:
            self._sections.remove_children()

    def open_section(self, section: DeclaredSettingsSection, *, index: int = 0) -> None:
        self._drawn.append((section, index, [], []))

    def draw_tree_part(self, field: DeclaredField) -> None:
        form = SectionFormView(field.state, ObjectFieldView.of(field.state, field.path.value))
        self._forms.append(form)
        self._drawn[-1][2].append(form)
        self._drawn[-1][3].append(form)

    def draw_agent_part(self) -> None:
        widgets, agent_forms = self.agent_widgets()
        host = containers.VerticalGroup(*widgets)
        section_forms = self._drawn[-1][3]
        self._agent_hosts.append((host, section_forms, agent_forms))
        self._drawn[-1][2].append(host)
        section_forms.extend(agent_forms)

    def agent_widgets(self) -> tuple[tuple[Widget, ...], list[SectionFormView]]:
        state = self.agent_state()
        if state is None:
            return (Static(self.agent_text, markup=False),), []
        forms = [
            SectionFormView(
                state,
                [ObjectGroupView(group, on_reset=partial(self.reset_agent_group, group))],
            )
            for group in self.agent_groups()
        ]
        self._forms.extend(forms)
        sources = ConfiguredRuleSources(self.rule_sources_text, markup=False)
        sources.display = self.rule_sources_match(self.filter_term)
        return (*forms, sources), forms

    def sections_drawn(self) -> None:
        entries = []
        for section, index, parts, section_forms in self._drawn:
            reset_all = ResetAllButton(section.title, partial(self.reset_section, section))
            widget = SettingsSection(
                *parts,
                title=section.title,
                collapsed=self.section_collapsed(section.title, index=index),
                header_control=reset_all,
            )
            entries.append((widget, section, index, section_forms))
        self._section_entries = entries

    def apply_section_filter(self, term: str) -> None:
        for widget, section, index, section_forms in self._section_entries:
            title_matched = bool(term) and term in section.title.lower()
            form_term = "" if title_matched else term
            matched = self.section_matches(section, form_term)
            for sources in widget.query(ConfiguredRuleSources):
                sources.display = self.rule_sources_match(form_term)
            for form in section_forms:
                form.filter(form_term)
                if term and any(part.display for part in form.parts):
                    matched = True
            widget.show_filtered(
                visible=matched,
                force_expanded=bool(term),
                saved_collapsed=self.section_collapsed(section.title, index=index),
            )

    def rebuild_agent_part(self) -> None:
        updated_hosts = []
        for host, section_forms, previous_forms in self._agent_hosts:
            previous = set(previous_forms)
            self._forms = [form for form in self._forms if form not in previous]
            section_forms[:] = [form for form in section_forms if form not in previous]
            host.remove_children()
            widgets, new_forms = self.agent_widgets()
            section_forms.extend(new_forms)
            host.mount_all(widgets)
            updated_hosts.append((host, section_forms, new_forms))
        self._agent_hosts = updated_hosts

    def finish(self) -> None:
        for form in self._forms:
            if form.is_mounted:
                form.finish()


class ObjectConfigurationDialog(FormModal[None]):
    """The right-click Properties: the view's Settings page in a dialog."""

    def __init__(self, view):
        super().__init__()
        self.form = SettingsProperties(view)

    def compose(self):
        with ModalPanel():
            yield self.form
            yield DismissButton("Done")

    def dismiss_control(self):
        self.form.finish()
        super().dismiss_control()


class ConfiguredView(ViewSettingsScope):
    footer_compact = True

    @property
    def configuration_mode(self):
        return self.id

    @property
    def view_action_panels(self):
        panel = ViewActionsPanel.panel_spec
        return (SideBar.Panel(title=panel.title, widget=ViewActions(self), id=panel.id, flex=panel.flex),)

    @property
    def session_settings_panel(self):
        return AgentProperties.panel(self)

    @property
    def settings_panel(self):
        panel = SettingsPanel.panel_spec
        return SideBar.Panel(title=panel.title, widget=SettingsProperties(self), id=panel.id, flex=panel.flex)

    @cached_property
    def _thread_sidebar_state(self):
        return SidebarState()

    def make_thread_sidebar(self):
        return ThreadSidebar(state=self._thread_sidebar_state)

    @cached_property
    def thread_sidebar(self):
        return self.make_thread_sidebar()

    def sidebars(self):
        return (self.thread_sidebar,)

    @on(events.Unmount)
    def stop_following_settings(self):
        self.close_configuration()

    @on(events.Click)
    def configuration_menu(self, event):
        if event.button != 3:
            return
        event.stop()
        event.prevent_default()
        # The properties form is shared; opening it never copies the state's values.
        ActionMenu.show(self.screen, Region.from_offset(event.screen_offset, (0, 0)),
                        self.display_name, [(self.open_configuration, "Properties…")])

    def open_configuration(self):
        self.app.push_screen(ObjectConfigurationDialog(self))
