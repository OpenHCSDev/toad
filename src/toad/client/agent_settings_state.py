"""Hierarchical agent settings hydrated into real linked ObjectStates.

Core owns ``GlobalAgentSettings`` (``Global -> Project -> [Channel] -> Thread``) and
exposes each scope's authored ancestor layers via ``CommsAgentSettingsTool`` /
``CommsSetAgentSettingsTool``. This module hydrates those ancestor layers into one linked
``ObjectState`` chain registered under an isolated ``ScopeKey`` namespace so the Settings
page's agent part (``toad.client.settings_panel``) renders live inheritance, exact
provenance labels and Reset-to-inherit.
"""

from __future__ import annotations

import itertools
from collections.abc import Callable, Mapping
from functools import cache

from agent_comms.nominal.field_codec import Description, FieldCodec
from agent_comms.registry.agent_settings import (
    AgentSettingsConfig,
    GlobalAgentSettings,
    builtin_default_values,
    setting_groups,
    setting_paths,
)
from agent_comms.registry.agent_settings_wire import (
    AgentSettingsScope,
    ScopedSettingsProjection,
)
from objectstate import ObjectStateRegistry, ScopeKey

from objectstate.scope_state import ScopeState
from pydantic import JsonValue
from python_introspect import ParameterInfo

from toad.sourced_state import ObjectSettingField, WholeState

_CHAIN_IDS = itertools.count(1)


@cache
def _concrete_declarations() -> tuple[dict[str, ParameterInfo], dict[str, type]]:
    """Concrete ``ParameterInfo`` and owning group type per path on ``GlobalAgentSettings``."""
    concrete_root = GlobalAgentSettings(
        **{group.name: group.concrete_type() for group in setting_groups()}
    )
    probe = ScopeState(concrete_root, scope_id="")
    owners: dict[str, type] = {}
    for group in setting_groups():
        owners[group.name] = GlobalAgentSettings
        for field_name in group.plans:
            owners[f"{group.name}.{field_name}"] = group.concrete_type
    return (dict(probe.parameter_structure.declarations), owners)


class AgentSettingField(ObjectSettingField):
    """One ``GlobalAgentSettings`` field on a scoped ``AgentScopeState``."""

    @property
    def declaration(self) -> ParameterInfo:
        declarations, _owners = _concrete_declarations()
        return declarations[self.path.value]

    @property
    def owner_type(self) -> type:
        _declarations, owners = _concrete_declarations()
        return owners[self.path.value]

    @property
    def help(self) -> str:
        description = self.metadata(Description)
        return description.value if description is not None else super().help

    @property
    def allows_override(self) -> bool:
        return True

    @property
    def overridden(self) -> bool:
        return self.state.parameters[self.path.value] is not None

    @property
    def source_detail(self) -> str:
        resolved = self.state.get_resolved_field(self.path.value)
        owner = resolved.source_type or self.owner_type
        core_scope = self.state.chain.core_scope_for_registry(resolved.source_scope)
        return f"{owner.__module__}.{owner.__qualname__} · {core_scope}"

    def validate(self, value: object) -> None:
        """Validate through Core's FieldCodec round-trip plus annotated bounds."""
        _group, plan = setting_paths()[self.path.value]
        encoded = FieldCodec.encode(value, plan.annotation)
        FieldCodec.decode(plan.annotation, encoded)
        if not isinstance(value, type):
            super().validate(value)



class AgentChainState(WholeState):
    """A state in an ``AgentSettingsChain``: a value it inherits is worded by the scope
    that supplies it. Every scope may hold every agent setting."""

    chain: AgentSettingsChain
    agent_scope: AgentSettingsScope

    @property
    def scope_label(self) -> str:
        return self.agent_scope.label

    def inherited_label(self, path: str) -> str:
        scope_id, _owner = self.get_provenance(path)
        return self.chain.inherited_text(scope_id)

    def source_text(self, path: str) -> str:
        """Where the value at ``path`` comes from: this scope, or the scope it inherits from."""
        if self.parameters[path] is not None:
            return self.agent_scope.authored_source_text
        return self.inherited_label(path)


class AgentScopeState(AgentChainState):
    """One scope layer in a linked ``Global -> Project -> [Channel] -> Thread`` chain."""

    def __init__(self, *, chain: AgentSettingsChain, agent_scope: AgentSettingsScope, registry_scope: str, parents: tuple[ScopeState, ...]) -> None:
        self.chain = chain
        self.agent_scope = agent_scope
        self._hydrating = False
        self._authored_raw: dict[str, object] = {}
        super().__init__(AgentSettingsConfig(), scope_id=registry_scope, parents=parents)
        self._authored_raw = {path: self.parameters.get(path) for path in setting_paths()}
        self.on_state_changed(self._state_changed)

    @property
    def visual_scope_id(self) -> str:
        """Canonical Core ScopeKey used for visual scope colors ("" for Global, etc.)."""
        return self.agent_scope.scope_id

    def field(self, path: str) -> AgentSettingField:
        return AgentSettingField(self, self.parameter_structure.path(path))

    def apply_wire_overrides(self, overrides: Mapping[str, JsonValue]) -> None:
        """Apply Core's authored layer overrides silently without echoing a write back."""
        plans = setting_paths()
        self._hydrating = True
        try:
            for dotted_path, (_group, plan) in plans.items():
                raw_wire = overrides.get(dotted_path)
                target_value = (
                    None
                    if raw_wire is None
                    else FieldCodec.decode(plan.annotation, raw_wire)
                )
                if self.parameters.get(dotted_path) != target_value:
                    self.update_parameter(dotted_path, target_value)
                self._authored_raw[dotted_path] = target_value
            self.mark_saved()
        finally:
            self._hydrating = False

    def _state_changed(self, paths: set[str]) -> None:
        if self._hydrating or not paths:
            return
        plans = setting_paths()
        updates: dict[str, JsonValue] = {}
        for dotted_path in sorted(paths):
            if dotted_path not in plans:
                continue
            raw_value = self.parameters.get(dotted_path)
            if raw_value == self._authored_raw.get(dotted_path):
                continue
            self._authored_raw[dotted_path] = raw_value
            _group, plan = plans[dotted_path]
            updates[dotted_path] = (
                None if raw_value is None else FieldCodec.encode(raw_value, plan.annotation)
            )
        if updates:
            self.chain.emit_edits(self.agent_scope, updates)

    def close(self) -> None:
        self.off_state_changed(self._state_changed)
        super().close()


class AgentSettingsChain:
    """Linked ``ObjectState`` ancestry hydrated from one Core ``ScopedSettingsProjection``.

    Registers a read-only built-in defaults floor followed by one ``AgentScopeState`` per
    scope in ``projection.ancestry``.
    """

    def __init__(
        self,
        projection: ScopedSettingsProjection,
        on_edit: Callable[[AgentSettingsScope, dict[str, JsonValue]], None],
    ) -> None:
        self._on_edit = on_edit
        self._prefix = str(ScopeKey.of("agent_settings", f"chain{next(_CHAIN_IDS)}"))
        self._states: dict[AgentSettingsScope, AgentScopeState] = {}
        self._registry_to_scope: dict[str, AgentSettingsScope] = {}
        self._registered: list[ScopeState] = []

        defaults = builtin_default_values()
        self.defaults_state = ScopeState(AgentSettingsConfig(), scope_id=self._prefix)
        for dotted_path, default_value in defaults.items():
            if default_value is not None:
                self.defaults_state.update_parameter(dotted_path, default_value)
        self.defaults_state.mark_saved()
        ObjectStateRegistry.register(self.defaults_state)
        self._registered.append(self.defaults_state)

        def state_for(scope_id: str) -> AgentScopeState:
            scope = AgentSettingsScope.parse(scope_id)
            if scope in self._states:
                return self._states[scope]
            parents = tuple(state_for(parent) for parent in projection.parents[scope_id]) or (self.defaults_state,)
            registry_scope = ScopeKey.SEPARATOR.join((self._prefix, f"layer{len(self._states)}"))
            state = AgentScopeState(
                chain=self, agent_scope=scope, registry_scope=registry_scope, parents=parents,
            )
            ObjectStateRegistry.register(state)
            self._registered.append(state)
            self._states[scope] = state
            self._registry_to_scope[registry_scope] = scope
            return state

        target = state_for(projection.scope)
        self.scopes: tuple[AgentSettingsScope, ...] = tuple(
            self._registry_to_scope[state.scope_id]
            for state in reversed(target.scope_mro) if state is not self.defaults_state
        )
        self.apply_projection(projection)

    def state_for(self, scope: AgentSettingsScope) -> AgentScopeState:
        return self._states[scope]

    def apply_projection(self, projection: ScopedSettingsProjection) -> None:
        self.projection = projection
        for scope in self.scopes:
            state = self._states[scope]
            state.apply_wire_overrides(projection.layers.get(scope.scope_id, {}))

    def inherited_text(self, registry_scope: str | None) -> str:
        if not registry_scope or registry_scope == self._prefix:
            return "Built-in default"
        source = self._registry_to_scope.get(registry_scope)
        if source is None:
            return "Built-in default"
        return f"Inherited from {source.label}"

    def core_scope_for_registry(self, registry_scope: str | None) -> str:
        if not registry_scope or registry_scope == self._prefix:
            return "built-in default"
        source = self._registry_to_scope.get(registry_scope)
        if source is None:
            return "built-in default"
        return source.scope_id or "global"

    def emit_edits(
        self, scope: AgentSettingsScope, updates: dict[str, JsonValue]
    ) -> None:
        self._on_edit(scope, updates)

    def close(self) -> None:
        for state in self._states.values():
            state.close()
        for state in reversed(self._registered):
            ObjectStateRegistry.unregister(state)
        self._registered.clear()
        self._states.clear()
        self._registry_to_scope.clear()
