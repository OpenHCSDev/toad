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

import asyncio
from abc import abstractmethod
from collections.abc import Coroutine, Iterator
from dataclasses import dataclass
from typing import ClassVar

from agent_comms.cli_support.cli_failures import CLI_FAILURES
from agent_comms.registry.agent_settings import setting_group, setting_groups
from agent_comms.team.rule_deal import RuleGateSettings
from agent_comms.registry.agent_settings_wire import (
    AgentSettingsScope,
    GlobalSettingsScope,
    ScopedSettingsProjection,
    SettingsScopeContext,
)
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.settings_tools import CommsAgentSettingsTool, CommsSetAgentSettingsTool
from toad.client.panel_spec import PanelSpec

from formbridge.forms.declared_fields import DeclaredField
from formbridge.forms.parameter_form_service import ParameterFormService
from pydantic import JsonValue

from toad.client.agent_settings_state import (
    AgentScopeState,
    AgentSettingField,
    AgentSettingsChain,
)
from toad.client.connection import Observing
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_panels import SettingsPanelMeta
from toad.client.view_settings import ConfigurationEditor
from toad.setting_declarations import SectionDrawing, SectionPart
from toad.sourced_state import SourcedState


@dataclass(frozen=True)
class SettingsSection:
    """One group of the settings tree as the page shows it: its title and its forms."""

    title: str
    parts: tuple[SectionPart, ...]


class SettingsPanel(SettingsPanelMeta, SectionDrawing, ConfigurationEditor):
    """The one Settings page for both frontends, at Global or view scope: scope header, live
    search across every section, collapsible sections with Reset All, and Core's agent settings."""

    loading_text: ClassVar[str] = "Loading agent settings…"
    search_placeholder: ClassVar[str] = "Search settings"
    reset_all_label: ClassVar[str] = "Reset All"
    rule_sources_title: ClassVar[str] = "Configured rule files (next refresh)"

    _chain: AgentSettingsChain | None
    _agent_text: str
    _filter_term: str
    _editing_registered: bool
    _scope_context: SettingsScopeContext
    _settings_states: dict[AgentSettingsScope, SourcedState]

    def init_settings(
        self, app, view=None, *, scope: AgentSettingsScope | None = None
    ) -> None:
        self._settings_app = app
        self._settings_view = view
        self._settings_io = asyncio.Lock()
        if view is not None:
            self.bind_view_settings()
            view.configuration_editors.add(self)
        else:
            self._settings_root = None
            self._scope_context = SettingsScopeContext.global_only()
            target = scope or GlobalSettingsScope()
            self._scopes = target.ancestry()
            self._settings_states = {
                item: app.saved_settings.scope_settings(item.ancestry()) for item in self._scopes
            }
            self._selected = target
        self._chain = None
        self._agent_text = self.loading_text
        self._filter_term = ""
        self._editing_registered = False
        self.section_state = SidebarState()
        """Which sections are open, by title."""

    def bind_view_settings(self) -> None:
        view = self._settings_view
        self._settings_root = view.coordination_root
        self._scope_context = view.configuration_context
        self._settings_states = view.configuration_states
        self._scopes = tuple(self._settings_states)
        self._selected = view.settings_target()[0]

    def prepare_configuration_rebind(self) -> None:
        self.finish()
        self.set_settings_enabled(False)

    def configuration_rebound(self) -> None:
        self.schedule_settings_persist(self.rebind_settings())

    def refresh_settings_binding(self) -> None:
        self.close_agent_settings_chain()
        self.bind_view_settings()
        self._agent_text = self.loading_text

    async def rebind_settings(self) -> None:
        """Pending old-context writes finish before the new-context projection is read."""
        try:
            async with self._settings_io:
                if not self.settings_panel_alive():
                    return
                self.refresh_settings_binding()
                await self.redraw_settings_binding()
                await self._load_agent_settings()
        finally:
            if self.settings_panel_alive():
                self.set_settings_enabled(True)

    def release_settings_binding(self) -> None:
        if self._settings_view is not None:
            self._settings_view.configuration_editors.discard(self)

    @staticmethod
    def reset_all_tooltip(label: str) -> str:
        return f"Reset all parameters in {label} to defaults"

    def default_section_collapsed(self, index: int) -> bool:
        """Sidebar settings open compact (all collapsed); Global Settings opens its first section."""
        return True if self._settings_view is not None else index > 0

    def section_spec(self, title: str, *, index: int = 0) -> PanelSpec:
        """The collapsible a section is framed in."""
        return PanelSpec(title=title, flex=False, collapsed=self.default_section_collapsed(index))

    def section_collapsed(self, title: str, *, index: int = 0) -> bool:
        return self.section_state.is_panel_collapsed(title, self.default_section_collapsed(index))

    # Open-edit session lifecycle (shared by Global Settings modals and sidebar panels).

    def start_editing(self) -> None:
        """While open, saving `saved_settings` first flushes edits still being typed here."""
        if not self._editing_registered:
            self._settings_app.saved_settings.open_edits.append(self.finish)
            self._editing_registered = True

    def stop_editing(self) -> None:
        if self._editing_registered:
            self._editing_registered = False
            open_edits = self._settings_app.saved_settings.open_edits
            if self.finish in open_edits:
                open_edits.remove(self.finish)

    def discard(self) -> None:
        """Throw away unsaved edits on `saved_settings`; every form repaints from restored state."""
        self._settings_app.saved_settings.discard()

    # Shared search & Reset All owners (no per-frontend copies).

    @property
    def filter_term(self) -> str:
        return self._filter_term

    def filter_sections(self, term: str) -> None:
        self._filter_term = term.strip().lower()
        self.apply_section_filter(self._filter_term)

    @staticmethod
    def field_matches(field: DeclaredField, term: str) -> bool:
        return not term or term in field.search_text

    def section_matches(self, section: SettingsSection, term: str) -> bool:
        if not term or term in section.title.lower():
            return True
        return any(part.matches(self, term) for part in section.parts)

    def tree_field_matches(self, field: DeclaredField, term: str) -> bool:
        if not term:
            return True
        state = field.state
        prefix = f"{field.path.value}."
        return any(
            self.field_matches(state.field(leaf.value), term)
            for leaf in state.parameter_structure.leaf_paths()
            if (leaf.value == field.path.value or leaf.value.startswith(prefix)) and state.admits(leaf.value)
        )

    def group_matches(self, group: AgentSettingField, term: str) -> bool:
        if not term or self.field_matches(group, term):
            return True
        state = group.state
        prefix = f"{group.path.value}."
        return any(
            self.field_matches(state.field(leaf.value), term)
            for leaf in state.parameter_structure.leaf_paths()
            if leaf.value == group.path.value or leaf.value.startswith(prefix)
        )

    def agent_groups_match(self, term: str) -> bool:
        if not term:
            return True
        if self.agent_state() is None:
            return False
        return self.rule_sources_match(term) or any(
            self.group_matches(group, term) for group in self.agent_groups()
        )

    @property
    def rule_sources_text(self) -> str:
        """Core's configured preview, not evidence of any session's past delivery."""
        assert self._chain is not None
        sources = self._chain.projection.rule_sources
        labels = "\n".join(source.label for source in sources)
        return f"{self.rule_sources_title}: {len(sources)}\n{labels or 'No files configured.'}"

    def rule_sources_match(self, term: str) -> bool:
        state = self.agent_state()
        if state is None:
            return False
        return (not term or term in self.rule_sources_text.lower()
                or self.group_matches(state.field(setting_group(RuleGateSettings).name), term))

    def reset_section(self, section: SettingsSection) -> None:
        self.finish()
        for part in section.parts:
            part.reset(self)

    def reset_fields(self, state: SourcedState, paths: list[str]) -> None:
        """Reset authors in declaration order, then discard the affected native drafts."""
        for path in paths:
            state.field(path).reset()
        self.restore_settings_fields(state, set(paths))

    @abstractmethod
    def restore_settings_fields(self, state: SourcedState, paths: set[str]) -> None:
        """Restore the affected native controls from their unchanged or reset author."""

    def reset_tree_field(self, field: DeclaredField) -> None:
        state = field.state
        prefix = f"{field.path.value}."
        self.reset_fields(state, [
            leaf.value for leaf in state.parameter_structure.leaf_paths()
            if (leaf.value == field.path.value or leaf.value.startswith(prefix)) and state.admits(leaf.value)
        ])

    def reset_agent_group(self, group: AgentSettingField) -> None:
        state = self.agent_state()
        if state is None:
            return
        self.finish()
        prefix = f"{group.path.value}."
        self.reset_fields(state, [
            leaf.value for leaf in state.parameter_structure.leaf_paths()
            if leaf.value == group.path.value or leaf.value.startswith(prefix)
        ])

    def reset_agent_groups(self) -> None:
        state = self.agent_state()
        if state is None:
            return
        groups = {group.path.value for group in self.agent_groups()}
        self.reset_fields(state, [
            leaf.value for leaf in state.parameter_structure.leaf_paths()
            if leaf.value.partition(".")[0] in groups
        ])

    # The page.

    @property
    def selected_scope(self) -> AgentSettingsScope:
        return self._selected

    def settings_state(self) -> SourcedState:
        """The settings tree at the chosen scope."""
        return self._settings_states[self._selected]

    def sections(self) -> Iterator[SettingsSection]:
        """Each group the tree shows at the chosen scope, in declaration order."""
        state = self.settings_state()
        for path, _parameter in ParameterFormService().parameters_for_state(state):
            field = state.field(path.value)
            parts = tuple(part for part in field.annotation.section_parts(field) if part.shown())
            if parts:
                yield SettingsSection(field.label, parts)

    def show_page(self) -> None:
        """Draw the scope header and every section of this object's scope."""
        self.show_scope(self._selected)
        self.clear_sections()
        for index, section in enumerate(self.sections()):
            self.open_section(section, index=index)
            for part in section.parts:
                part.draw(self)
        self.sections_drawn()
        if self._filter_term:
            self.apply_section_filter(self._filter_term)

    def agent_state(self) -> AgentScopeState | None:
        """Core's agent settings at the chosen scope, once Core answered."""
        return None if self._chain is None else self._chain.state_for(self._selected)

    def agent_groups(self) -> tuple[AgentSettingField, ...]:
        """Each group of Core's agent settings Core reads at the chosen scope (the group's
        `ReadAt`); a value nothing reads is never shown as if it were live."""
        state = self.agent_state()
        return tuple(state.field(group.name) for group in setting_groups()
                     if group.read_at.reads(self._selected))

    @property
    def agent_text(self) -> str:
        """Why Core's agent settings are not on the page yet."""
        return self._agent_text

    # Core's agent settings.

    def _observed(self) -> Observing:
        access = self._settings_app.coordination_access
        root = self._settings_root
        return access.observing(root) if root is not None else access.open_current()

    def _core_access(self) -> CoreAccess:
        return self._observed().core

    def _read_agent_settings(self) -> ScopedSettingsProjection:
        """This scope's projection, read from Core off the UI loop."""
        return self._core_access().call(CommsAgentSettingsTool(
            scope=self._selected.scope_id,
            channel=self._scope_context.selected.context_channel,
        ))

    async def load_agent_settings(self) -> None:
        """Read the view's scoped projection without racing writes or a binding change."""
        async with self._settings_io:
            await self._load_agent_settings()

    async def _load_agent_settings(self) -> None:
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
        core = self._core_access()
        command = CommsSetAgentSettingsTool(
            scope=scope.scope_id,
            values=updates,
            channel=self._scope_context.selected.context_channel,
        )
        self.schedule_settings_persist(self._persist_edits(core, command))

    async def _persist_edits(self, core: CoreAccess, command: CommsSetAgentSettingsTool) -> None:
        async with self._settings_io:
            try:
                projection = await self.run_settings_thread(lambda: core.call(command))
            except CLI_FAILURES as error:
                if self.settings_panel_alive():
                    self._settings_app.show_error(error, "Agent settings")
                    await self._load_agent_settings()
                return
            if not self.settings_panel_alive() or self._chain is None:
                return
            sources_changed = self._chain.projection.rule_sources != projection.rule_sources
            self._chain.apply_projection(projection)
            if sources_changed:
                self.agent_settings_changed()

    def close_agent_settings_chain(self) -> None:
        if self._chain is not None:
            self._chain.close()
            self._chain = None

    async def run_settings_thread(self, work):
        """Core round-trips block, so they run on the app's preparation thread, never the UI loop."""
        return await self._settings_app.preparation.run_thread(work)

    # What each frontend draws with.

    @abstractmethod
    def set_settings_enabled(self, enabled: bool) -> None:
        """Pause input while a retained page changes its read and write binding."""

    async def redraw_settings_binding(self) -> None:
        """Replace the old graph's forms, keeping the page's search and section state."""
        await self.unmount_settings_sections()
        self.show_page()
        await self.mount_settings_sections()

    async def unmount_settings_sections(self) -> None:
        """Toolkits with explicit mounts remove the old sections before drawing."""

    async def mount_settings_sections(self) -> None:
        """Toolkits with explicit mounts attach the newly drawn sections."""

    @abstractmethod
    def settings_panel_alive(self) -> bool: ...

    @abstractmethod
    def schedule_settings_persist(self, coro: Coroutine) -> None: ...

    @abstractmethod
    def show_scope(self, scope: AgentSettingsScope) -> None:
        """Display the read-only header naming the object scope this page edits."""

    @abstractmethod
    def clear_sections(self) -> None:
        """Remove every section the page shows."""

    @abstractmethod
    def open_section(self, section: SettingsSection, *, index: int = 0) -> None:
        """Start a collapsible section; the parts drawn next go into it."""

    def sections_drawn(self) -> None:
        """Every section's parts are drawn; a frontend that builds a section whole adds them now."""

    @abstractmethod
    def apply_section_filter(self, term: str) -> None:
        """Filter visible settings across all sections by normalized lowercase ``term``."""

    def agent_settings_changed(self) -> None:
        """Core's agent settings arrived or failed: rebuild the agent part and reapply active search."""
        self.rebuild_agent_part()
        if self._filter_term:
            self.apply_section_filter(self._filter_term)

    @abstractmethod
    def rebuild_agent_part(self) -> None:
        """Replace the frontend's rendered agent-part widgets after Core answered."""

    @abstractmethod
    def finish(self) -> None:
        """Commit what the user is still typing into the page's forms."""
