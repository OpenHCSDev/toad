"""A viewed object's state and its two presentations, inherited by files and conversations."""
from functools import cached_property
from agent_comms.registry.agent_settings_wire import AgentSettingsScope
from formbridge.forms.declared_fields import DeclaredField
from metaclass_registry.mro_dispatch import handles
from textual import containers, events, on, work
from textual._callback import invoke
from textual.geometry import Region
from textual.widget import Widget
from textual.widgets import OptionList, Select, Static
from textual.widgets.select import NoBlankChoiceSelect
from toad.client.session_settings import SessionSettingsPanel
from toad.client.settings_panel import SettingsPanel
from toad.core.events import ConfigurationChanged
from toad.core_event_carrier import CoreEventReceiver
from toad.forms.object_configuration import ObjectFieldView, SectionFormView
from toad.native_style import FillHeight
from toad.screens.modal import DismissibleScreen, ModalPanel
from toad.forms.presentation import FormModal
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_panels import ActionPropertiesPanel, ViewActionsPanel
from toad.settings_scope import ViewSettingsScope
from toad.widgets.acting_button import DismissButton
from toad.widgets.comms_command_dialog import CommandForm
from toad.widgets.comms_menu import ActionMenu, ContextMenuItem
from toad.widgets.model_switcher import SessionForm
from toad.widgets.side_bar import (
    SideBar,
    SideBarCollapsible,
    SidebarPanelWidget,
    ThreadSidebar,
)


class FormSidebarPanel(FillHeight, SidebarPanelWidget):
    """A sidebar panel backed by a form whose pending edits finish with the panel."""

    def finish(self):
        self.form.finish()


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


class ActionProperties(ActionPropertiesPanel, CommandForm, SidebarPanelWidget):
    """The original backend operation form, using its original target writer."""

    def __init__(self, context, definition, fields):
        self.context = context
        super().__init__(definition, context.title, fields, context.observed.core)


class ViewActions(ViewActionsPanel, FillHeight, SidebarPanelWidget):
    """The viewed object's right-click options inside the view settings bar, rendering the
    exact `MenuEntry` list from `ViewSettingsOwner.view_menu_entries`."""

    def __init__(self, view) -> None:
        super().__init__()
        self.view = view
        self._options = OptionList()

    def compose(self):
        yield self._options

    @on(events.Mount)
    def load_actions(self) -> None:
        self.run_worker(self._refresh(), group="view-actions", exclusive=True)

    async def _refresh(self) -> None:
        entries = await self.view.view_menu_entries()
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

    @property
    def panel_state(self):
        return self.query_ancestor(SettingsProperties).section_state


class SettingsProperties(SettingsPanel, FillHeight, SidebarPanelWidget):
    """The Settings page in Textual: the scope selector, then each section of the chosen
    scope as a collapsible holding its forms."""

    def __init__(self, view) -> None:
        super().__init__()
        self.init_settings(view.app, view)
        # The blank state stays legal, but is never offered as a choice.
        self._scope_select: NoBlankChoiceSelect[AgentSettingsScope] = NoBlankChoiceSelect((), compact=True)
        self._sections = containers.VerticalScroll()
        self._drawn: list[tuple[str, list[Widget]]] = []
        self._forms: list[SectionFormView] = []
        self._agent_hosts: list[containers.VerticalGroup] = []

    def compose(self):
        yield self._scope_select
        yield self._sections

    @on(events.Mount)
    def open_page(self) -> None:
        self.show_page()
        self.run_worker(self.load_agent_settings(), group="settings-load", exclusive=True)

    @on(events.Unmount)
    def stop_settings(self) -> None:
        for group in ("settings-load", "settings-save"):
            self.workers.cancel_group(self, group)
        self.close_agent_settings_chain()

    @on(Select.Changed)
    def scope_selected(self, event: Select.Changed) -> None:
        if event.select is self._scope_select and event.value is not Select.NULL:
            event.stop()
            self.select_scope(event.value)

    def settings_panel_alive(self) -> bool:
        return self.is_mounted

    def schedule_settings_persist(self, coro) -> None:
        self.run_worker(coro, group="settings-save", exclusive=False)

    def show_scopes(self, scopes, selected, *, choosable: bool) -> None:
        with self.prevent(Select.Changed):
            self._scope_select.set_options([(scope.label, scope) for scope in scopes])
            self._scope_select.value = selected
        self._scope_select.display = choosable

    def clear_sections(self) -> None:
        self._drawn, self._forms, self._agent_hosts = [], [], []
        self._sections.remove_children()

    def open_section(self, title: str) -> None:
        self._drawn.append((title, []))

    def draw_tree_part(self, field: DeclaredField) -> None:
        form = SectionFormView(field.state, ObjectFieldView.of(field.state, field.path.value))
        self._forms.append(form)
        self._drawn[-1][1].append(form)

    def draw_agent_part(self) -> None:
        host = containers.VerticalGroup(*self.agent_widgets())
        self._agent_hosts.append(host)
        self._drawn[-1][1].append(host)

    def agent_widgets(self) -> tuple[Widget, ...]:
        state = self.agent_state()
        if state is None:
            return (Static(self.agent_text, markup=False),)
        forms = tuple(SectionFormView(state, [ObjectFieldView.from_field(group)])
                      for group in self.agent_groups())
        self._forms.extend(forms)
        return forms

    def sections_drawn(self) -> None:
        self._sections.mount_all(SettingsSection(*parts, title=title, collapsed=self.section_collapsed(title))
                                 for title, parts in self._drawn)

    def agent_settings_changed(self) -> None:
        for host in self._agent_hosts:
            replaced = set(host.children)
            self._forms = [form for form in self._forms if form not in replaced]
            host.remove_children()
            host.mount_all(self.agent_widgets())

    def finish(self) -> None:
        for form in self._forms:
            if form.is_mounted:
                form.finish()


class ObjectConfigurationDialog(FormModal[None], DismissibleScreen[None]):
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
