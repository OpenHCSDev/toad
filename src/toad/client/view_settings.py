"""A viewed object's own settings, owned once for both frontends.

Textual's `ViewSettingsScope` and Qt's conversation and thread views inherit these owners. A
view's settings are the layer of its scope in Core's scope chain (Global -> Project ->
[Channel] -> Thread, `AgentSettingsScope`): the app holds one layer per scope, each following
the one above it, so two views of one thread read one layer, and a project's value reaches
every thread in it. A setting declaration names the scopes that may hold it
(`SettingsDeclaration(scopes=...)`).
"""

from __future__ import annotations

from abc import abstractmethod
from functools import cached_property
from typing import TYPE_CHECKING

from agent_comms.registry.agent_settings_wire import AgentSettingsScope
from objectstate import ObjectState, ObjectStateRegistry

from toad.client.menu_entry import MenuEntry
from toad.client.sidebar_panels import PanelSpec
from toad.command_catalog import CommandCatalog
from toad.setting_declarations import Effect
from toad.sourced_state import SourcedState

if TYPE_CHECKING:
    from toad.preferences import SavedSettings, ToadSettings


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


class ViewSettingsOwner:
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
    def configuration_state(self) -> SourcedState:
        """This view's scope's settings: what it reads, and what its Settings page edits
        first. The view follows every change its scope resolves."""
        state = self.app.saved_settings.scope_settings(self.settings_scopes())
        state.on_resolved_changed(self.apply_settings_changes)
        return state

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
    def configuration_action_panel(action) -> PanelSpec:
        """The settings pane entry a configuration action is listed under."""
        return PanelSpec(title=action.label, flex=True)

    def close_configuration(self) -> None:
        """Stop following the scope's settings when the view retires; the layer stays with
        the app for the other views of its scope."""
        if "configuration_state" in vars(self):
            self.configuration_state.off_resolved_changed(self.apply_settings_changes)
            del self.configuration_state


class ApplicationSettings:
    """An application's own ToadSettings lifecycle, inherited by ClientApplication and ThemedApp."""

    _saved_settings: SavedSettings | None = None

    @property
    def saved_settings(self) -> SavedSettings:
        """The settings holder this launch reads and writes, opened lazily on first access."""
        if self._saved_settings is None:
            self._saved_settings = self.open_settings()
            ObjectStateRegistry.register(self._saved_settings.state)
        return self._saved_settings

    @saved_settings.setter
    def saved_settings(self, value: SavedSettings) -> None:
        if self._saved_settings is value:
            return
        self._saved_settings = value
        ObjectStateRegistry.register(value.state)

    @abstractmethod
    def open_settings(self) -> SavedSettings:
        """Build the initial SavedSettings for this application."""

    @property
    def settings(self) -> ToadSettings:
        """The settings in use, to read from; `saved_settings` changes and saves them."""
        return self.saved_settings.current

    @property
    def configuration_state(self) -> ObjectState:
        """The ObjectState backing `settings`; SettingsReader widgets resolve to this."""
        return self.saved_settings.state
