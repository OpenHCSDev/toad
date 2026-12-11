"""A viewed object's own settings, owned once for both frontends.

Textual's `ViewSettingsScope` and Qt's conversation and thread views inherit these owners. A
view's settings follow Core's ordered parent graph through native ObjectState inheritance.
The app holds one saved author per scope; each view owns its inherited read context, so
views of one thread can read different channel parents while editing the same author.
A setting declaration names the scopes that may hold it
(`SettingsDeclaration(scopes=...)`).
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cached_property
from weakref import WeakSet

from agent_comms.registry.agent_settings_wire import AgentSettingsScope, SettingsScopeContext
from objectstate import ObjectState, ObjectStateRegistry

from toad.client.menu_entry import MenuEntry
from toad.client.session_scope import SessionScope
from toad.client.sidebar_panels import PanelSpec
from toad.command_catalog import CommandCatalog
from toad.setting_declarations import Effect
from toad.sourced_state import SourcedState
from toad.thread_sidebar_declarations import CommsSidebarPanel


class SettingsReading:
    """Something that reads the settings of the view it sits in: that view's overrides, else
    the app's. A frontend says which scope that is: Textual finds it among the widget's
    ancestors (`SettingsReader`), a Qt widget is handed it when it is built."""

    configuration_scope: ViewSettingsOwner

    @property
    def configuration_state(self):
        return self.configuration_scope.configuration_state

    @property
    def settings(self):
        return self.configuration_state.fields


class ConfigurationEditor:
    """A retained editor follows its view's read-graph lifetime."""

    @abstractmethod
    def prepare_configuration_rebind(self) -> None:
        """Flush editing before the old graph is released."""

    @abstractmethod
    def configuration_rebound(self) -> None:
        """Rebuild from the view's new graph after its identity or parent changes."""


class ViewSettingsOwner(SessionScope):
    """A file, thread or channel reads its scope's settings and follows their changes.

    A plain parent, as `SessionScope` is: ABCMeta would conflict with each toolkit's widget
    metaclass. The view names its scope (`settings_target`); its settings are that scope's
    layer, which the app holds. A changed value reaches the view's open widgets through its
    `settings_widgets` (each `Effect` asks for them by capability)."""

    @property
    @abstractmethod
    def configuration_mode(self) -> str:
        """The session-navigation mode this view's tab is listed under."""

    def settings_target(self) -> tuple[AgentSettingsScope, str]:
        """This view's scope (Global, Project, Channel or Thread) and the channel a thread
        scope sits under, if any."""
        return self.navigation_target.settings_target(self)

    @cached_property
    def configuration_context(self) -> SettingsScopeContext:
        """The prepared declarations for this view, before its first settings read."""
        return self.navigation_target.settings_context(self)

    @cached_property
    def configuration_states(self) -> dict[AgentSettingsScope, SourcedState]:
        scope, _channel = self.settings_target()
        return self.app.saved_settings.scope_contexts(
            scope, self.configuration_context, context_id=self.configuration_mode
        )

    @cached_property
    def configuration_state(self) -> SourcedState:
        """This view reads its native graph; field edits target its saved author."""
        scope, _channel = self.settings_target()
        state = self.configuration_states[scope]
        state.on_resolved_changed(self.apply_settings_changes)
        return state

    def select_settings_parent(self, context: SettingsScopeContext) -> None:
        """An already-open view follows its newly selected parent without editing authors."""
        if self.settings_parent_context == context:
            return
        reading = "configuration_state" in vars(self)
        with self.rebind_configuration():
            self.settings_parent_context = context
        if reading:
            self.apply_settings_changes(set(self.configuration_state.parameters))

    @cached_property
    def configuration_editors(self) -> WeakSet[ConfigurationEditor]:
        """The view does not retain closed editor widgets."""
        return WeakSet()

    @contextmanager
    def rebind_configuration(self) -> Iterator[None]:
        """Finish old edits, change the binding, then refresh retained readers and editors."""
        editors = tuple(self.configuration_editors)
        for editor in editors:
            editor.prepare_configuration_rebind()
        self.close_configuration()
        yield
        for editor in editors:
            editor.configuration_rebound()

    def apply_settings_changes(self, paths: set[str]) -> None:
        """Changes this view's scope resolved: each view-wide effect repaints this view."""
        state = self.configuration_state
        applied: set[object] = set()
        for path in sorted(paths):
            if not state.admits(path):
                continue  # The global settings already applied it app-wide.
            field = state.field(path)
            if (effect := field.metadata(Effect)) is not None and (key := effect.batch_key(field)) not in applied:
                applied.add(key)
                effect.apply_in_view(self, field)

    def configuration_actions(self) -> tuple:
        """The backend operations that configure this view's subject (a thread's model,
        thinking level, service tier for its next turn), as (context, action, fields).
        Reads Core: run it off the UI loop."""
        entries = []
        for context in self.navigation_target.configuration_contexts(self):
            for action in context.available_actions():
                for configuration in action.declaration.configuration_actions(action):
                    entries.append((context, configuration, configuration.editable_fields))
        return tuple(entries)

    async def view_menu_entries(self) -> tuple[MenuEntry, ...]:
        """The right-click options for this view (thread, channel, or file), read from the
        same declared menu owners (`CommandCatalog.pointer_menu` and `tab_menu`) so the view
        settings bar stays one declaration with right-click."""
        contexts = await self.app.preparation.run_thread(
            self.navigation_target.configuration_contexts, self
        )
        entries: list[MenuEntry] = []
        for context in contexts:
            entries.extend(await CommandCatalog.pointer_menu(context))
        if not entries and self.configuration_mode:
            entries.extend(self.app.session_navigation.tab_menu(self.configuration_mode))
        return tuple(entries)

    @staticmethod
    def configuration_action_panel() -> PanelSpec:
        """Core configuration forms belong to the viewed thread's Comms panel."""
        return CommsSidebarPanel.panel_spec()

    def close_configuration(self) -> None:
        """Release this view's read graph, keeping shared saved authors alive."""
        if "configuration_state" in vars(self):
            self.configuration_state.off_resolved_changed(self.apply_settings_changes)
            del self.configuration_state
        if "configuration_states" in vars(self):
            for state in reversed(tuple(self.configuration_states.values())):
                state.release_context()
            del self.configuration_states
        if "configuration_context" in vars(self):
            del self.configuration_context

    async def _prepare_content(self) -> None:
        """Prepare this view's initial content once navigation has bound it."""


class ApplicationSettings:
    """An application's own ToadSettings lifecycle, inherited by ClientApplication and ThemedApp."""

    _saved_settings: object = None

    @property
    def saved_settings(self):
        """The settings holder this launch reads and writes, opened lazily on first access."""
        if self._saved_settings is None:
            self._saved_settings = self.open_settings()
            ObjectStateRegistry.register(self._saved_settings.state)
        return self._saved_settings

    @saved_settings.setter
    def saved_settings(self, value) -> None:
        if self._saved_settings is value:
            return
        self._saved_settings = value
        ObjectStateRegistry.register(value.state)

    @abstractmethod
    def open_settings(self):
        """Build the initial SavedSettings for this application."""

    @property
    def settings(self):
        """The settings in use, to read from; `saved_settings` changes and saves them."""
        return self.saved_settings.current

    @property
    def configuration_state(self) -> ObjectState:
        """The ObjectState backing `settings`; SettingsReader widgets resolve to this."""
        return self.saved_settings.state
