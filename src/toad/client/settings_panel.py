"""The thread sidebar's one Settings page, owned once for both frontends.

The page draws the settings tree at one scope of the viewed object's chain (Global -> Project
-> [Channel] -> Thread, Core's `AgentSettingsScope`), the view's own scope first. Each group of
the tree is a section; the group's declaration says what the section holds
(`SettingsDeclaration.section_parts`): its own form, and for the agent group, Core's agent
settings for the same scope too. Every value names where it comes from, an unset one previews
what it inherits, and Reset gives the inherited value back.

Core owns its agent settings: the page reads the scope's ancestor layers from Core
(`CommsAgentSettingsTool`) into a linked `AgentSettingsChain` and writes each edit back
(`CommsSetAgentSettingsTool`). Textual's `SettingsProperties` and Qt's `QtSettingsProperties`
inherit `SettingsPanel` and supply only widgets.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Coroutine, Iterator
from dataclasses import dataclass
from typing import ClassVar

from agent_comms.cli_support.cli_failures import CLI_FAILURES
from agent_comms.registry.agent_settings_wire import AgentSettingsScope, ScopedSettingsProjection
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.sidebar import CommsAgentSettingsTool, CommsSetAgentSettingsTool
from formbridge.forms.parameter_form_service import ParameterFormService
from pydantic import JsonValue

from toad.client.agent_settings_state import (
    AgentScopeState,
    AgentSettingField,
    AgentSettingsChain,
    CoreGroupReading,
    agent_group_schemas,
)
from toad.client.connection import Observing
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_panels import PanelSpec
from toad.setting_declarations import SectionDrawing, SectionPart
from toad.sourced_state import SourcedState


@dataclass(frozen=True)
class SettingsSection:
    """One group of the settings tree as the page shows it: its title and its forms."""

    title: str
    parts: tuple[SectionPart, ...]


class SettingsPanel(SectionDrawing):
    """The Settings page: a scope chosen from the view's chain, then that scope's sections."""

    panel_spec: ClassVar[PanelSpec] = PanelSpec(title="Settings", flex=True, id="settings")
    panel_identity: ClassVar[object] = "settings"
    loading_text: ClassVar[str] = "Loading agent settings…"

    _chain: AgentSettingsChain | None
    _agent_text: str

    def init_settings(self, app, view) -> None:
        self._settings_app = app
        self._settings_view = view
        self._scopes = view.settings_scopes()
        self._selected = self._scopes[-1]
        self._chain = None
        self._agent_text = self.loading_text
        self.section_state = SidebarState()
        """Which sections are open, by title: kept while the page switches scope."""

    def section_spec(self, title: str) -> PanelSpec:
        """The collapsible a section is framed in; a section opens closed."""
        return PanelSpec(title=title, flex=False, collapsed=True)

    def section_collapsed(self, title: str) -> bool:
        return self.section_state.is_panel_collapsed(title, True)

    # The page.

    @property
    def selected_scope(self) -> AgentSettingsScope:
        return self._selected

    def settings_state(self) -> SourcedState:
        """The settings tree at the chosen scope."""
        return self._settings_app.saved_settings.scope_settings(self._scopes[:self._scopes.index(self._selected) + 1])

    def sections(self) -> Iterator[SettingsSection]:
        """Each group the tree shows at the chosen scope, in declaration order."""
        state = self.settings_state()
        for path, _parameter in ParameterFormService().parameters_for_state(state):
            field = state.field(path.value)
            parts = tuple(part for part in field.annotation.section_parts(field) if part.shown())
            if parts:
                yield SettingsSection(field.label, parts)

    def show_page(self) -> None:
        """Draw the scope selector and every section of the chosen scope."""
        self.show_scopes(self._scopes, self._selected, choosable=len(self._scopes) > 1)
        self.clear_sections()
        for section in self.sections():
            self.open_section(section.title)
            for part in section.parts:
                part.draw(self)
        self.sections_drawn()

    def select_scope(self, scope: AgentSettingsScope) -> None:
        if scope == self._selected:
            return
        self.finish()
        self._selected = scope
        self.show_page()

    def agent_state(self) -> AgentScopeState | None:
        """Core's agent settings at the chosen scope, once Core answered."""
        return None if self._chain is None else self._chain.state_for(self._selected)

    def agent_groups(self) -> tuple[AgentSettingField, ...]:
        """Each group of Core's agent settings Core reads at the chosen scope
        (`CoreGroupReading`); a value nothing reads is never shown as if it were live."""
        state = self.agent_state()
        return tuple(state.field(group.name) for group in agent_group_schemas()
                     if CoreGroupReading.reads(group.concrete_type, self._selected))

    @property
    def agent_text(self) -> str:
        """Why Core's agent settings are not on the page yet."""
        return self._agent_text

    # Core's agent settings.

    def _observed(self) -> Observing:
        access = self._settings_app.coordination_access
        root = self._settings_view.coordination_root
        return access.observing(root) if root is not None else access.open_current()

    def _core_access(self) -> CoreAccess:
        return self._observed().core

    def _read_agent_settings(self) -> ScopedSettingsProjection:
        """The view's scoped projection, read from Core off the UI loop."""
        scope, channel = self._settings_view.settings_target()
        return self._core_access().call(CommsAgentSettingsTool(scope=scope.scope_id, channel=channel))

    async def load_agent_settings(self) -> None:
        """Read the view's scoped projection from Core off the UI loop and hydrate the chain."""
        try:
            projection = await self.run_settings_thread(self._read_agent_settings)
        except CLI_FAILURES as error:
            if self.settings_panel_alive():
                self._agent_text = f"Agent settings unavailable: {error}"
                self.agent_settings_changed()
            return
        if not self.settings_panel_alive():
            return
        self.close_agent_settings_chain()
        self._chain = AgentSettingsChain(projection, self._on_chain_edit)
        self.agent_settings_changed()

    def _on_chain_edit(self, scope: AgentSettingsScope, updates: dict[str, JsonValue]) -> None:
        self.schedule_settings_persist(self._persist_edits(scope, updates))

    async def _persist_edits(self, scope: AgentSettingsScope, updates: dict[str, JsonValue]) -> None:
        _target, channel = self._settings_view.settings_target()
        try:
            projection = await self.run_settings_thread(
                lambda: self._core_access().call(
                    CommsSetAgentSettingsTool(scope=scope.scope_id, values=updates, channel=channel)))
        except CLI_FAILURES as error:
            if self.settings_panel_alive():
                self._settings_app.show_error(error, "Agent settings")
                await self.load_agent_settings()
            return
        if not self.settings_panel_alive() or self._chain is None:
            return
        self._chain.apply_projection(projection)

    def close_agent_settings_chain(self) -> None:
        if self._chain is not None:
            self._chain.close()
            self._chain = None

    async def run_settings_thread(self, work):
        """Core round-trips block, so they run on the app's preparation thread, never the UI loop."""
        return await self._settings_app.preparation.run_thread(work)

    # What each frontend draws with.

    @abstractmethod
    def settings_panel_alive(self) -> bool: ...

    @abstractmethod
    def schedule_settings_persist(self, coro: Coroutine) -> None: ...

    @abstractmethod
    def show_scopes(self, scopes: tuple[AgentSettingsScope, ...], selected: AgentSettingsScope,
                    *, choosable: bool) -> None:
        """The scope selector holding ``scopes`` at ``selected``, filled without announcing a
        change and shown only when ``choosable``."""

    @abstractmethod
    def clear_sections(self) -> None:
        """Remove every section the page shows."""

    @abstractmethod
    def open_section(self, title: str) -> None:
        """Start a collapsible section; the parts drawn next go into it."""

    def sections_drawn(self) -> None:
        """Every section's parts are drawn; a frontend that builds a section whole adds them now."""

    @abstractmethod
    def agent_settings_changed(self) -> None:
        """Core's agent settings arrived or failed: the agent part shows them now."""

    @abstractmethod
    def finish(self) -> None:
        """Commit what the user is still typing into the page's forms."""
