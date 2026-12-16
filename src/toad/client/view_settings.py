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

from toad.client.application import ClientApplication
from toad.client.menu_entry import MenuEntry
from toad.client.panel_spec import PanelSpec
from toad.client.session_scope import SessionScope
from toad.command_catalog import CommandCatalog
from toad.setting_declarations import Effect
from toad.sourced_state import ScopeLayerListener, SourcedState
from toad.thread_sidebar_declarations import CommsSidebarPanel


class SettingsReading:
    """Something that reads the settings of the view it sits in: that view's overrides, else
    the app's. A frontend says which scope that is: Textual finds it among the widget's
    ancestors (`SettingsReader`), a Qt widget is handed it when it is built."""

    configuration_scope: ViewSettingsOwner

    @property
    def read_configuration_state(self):
        return self.configuration_scope.read_configuration_state

    @property
    def configuration_state(self):
        return self.read_configuration_state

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


class ViewSettingsOwner(SessionScope, ScopeLayerListener):
    """A file, thread or channel reads its scope's settings and follows their changes.

    A plain parent, as `SessionScope` is: ABCMeta would conflict with each toolkit's widget
    metaclass. The view names its scope (`settings_target`); its settings are that scope's
    layer, which the app holds. A changed value reaches the view's open widgets through its
    `settings_widgets` (each `Effect` asks for them by capability)."""

    app: ClientApplication
    _read_state: SourcedState | None = None
    _read_scope_graph: frozenset[AgentSettingsScope] = frozenset()

    def view_settings_entries(self, contents) -> tuple:
        """Only an owner of a settings read graph supplies its sidebar editor."""
        return (contents.settings_entry(self),)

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
        self._detach_read_state()
        scope, _channel = self.settings_target()
        state = self.configuration_states[scope]
        state.on_resolved_changed(self.apply_settings_changes)
        return state

    @property
    def read_configuration_state(self) -> SourcedState:
        """Resolved settings for read-only viewing without allocating empty `ScopeSettings` or
        `ScopedSettingsContext` graphs when zero or one scope in this view's ancestry carries
        overrides. Materializes `configuration_state` when two or more scopes merge or an editor
        opens."""
        if "configuration_state" in vars(self):
            return self.configuration_state
        if self._read_state is not None:
            return self._read_state
        scope, _channel = self.settings_target()
        shared, graph = self.app.saved_settings.read_scope_state(scope, self.configuration_context)
        if shared is None:
            return self.configuration_state
        self._read_state = shared
        self._read_scope_graph = graph
        if shared is not self.app.saved_settings.state:
            shared.on_resolved_changed(self.apply_settings_changes)
        self.app.saved_settings.add_scope_listener(self)
        return shared

    def _detach_read_state(self) -> None:
        state = self._read_state
        if state is None:
            return
        self._read_state = None
        self._read_scope_graph = frozenset()
        if state is not self.app.saved_settings.state:
            state.off_resolved_changed(self.apply_settings_changes)
        self.app.saved_settings.remove_scope_listener(self)

    def scope_layer_opened(self, opened_scope: object) -> None:
        """A saved scope layer opened in `SavedSettings`: if it sits in this view's parent graph,
        refresh our read binding and apply any newly inherited overrides."""
        if "configuration_state" in vars(self) or self._read_state is None:
            return
        if opened_scope not in self._read_scope_graph:
            return
        self._detach_read_state()
        self.apply_settings_changes(set(self.read_configuration_state.parameters))

    def select_settings_parent(self, context: SettingsScopeContext) -> None:
        """An already-open view follows its newly selected parent without editing authors."""
        if self.settings_parent_context == context:
            return
        reading = "configuration_state" in vars(self) or self._read_state is not None
        with self.rebind_configuration():
            self.settings_parent_context = context
        if reading:
            self.apply_settings_changes(set(self.read_configuration_state.parameters))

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
        scope, _channel = self.settings_target()
        state = self.read_configuration_state
        applied: set[object] = set()
        for path in sorted(paths):
            if path not in state.parameters:
                continue
            field = state.field(path)
            if not field.owner_type.admits_field(field.path.field_name, scope):
                continue  # The global settings already applied it app-wide.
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
        """The viewed subject's declared actions; the workspace adds its tab navigation."""
        contexts = await self.app.preparation.run_thread(
            self.navigation_target.configuration_contexts, self
        )
        entries: list[MenuEntry] = []
        for context in contexts:
            entries.extend(await CommandCatalog.pointer_menu(context))
        return tuple(entries)

    @staticmethod
    def configuration_action_panel() -> PanelSpec:
        """Core configuration forms belong to the viewed thread's Comms panel."""
        return CommsSidebarPanel.panel_spec()

    def close_configuration(self) -> None:
        """Release this view's read graph, keeping shared saved authors alive."""
        self._detach_read_state()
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
