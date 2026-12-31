"""The user's settings: their declarations, the state that holds them, and the file.

Each setting is a dataclass field. Its type and `Annotated` metadata say what
it holds, what it is called, which values it accepts and what the app does when
it changes; the string after it is its help. `SavedSettings` keeps the values in
one ObjectState and saves them to `toad.json`.
"""

from __future__ import annotations

import asyncio
import builtins
import json
from abc import abstractmethod
from functools import cached_property
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Self, cast
from uuid import uuid4
from weakref import WeakSet

from agent_comms.messaging.display_order import ThreadSort
from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.registry.agent_settings_wire import AgentSettingsScope, SettingsScopeContext
from agent_comms.registry.roster_visibility import RosterVisibility
from agent_comms.storage.locked_store import FilesRequest
from agent_comms.storage.typed_table import ExternalStore
from objectstate import (
    DottedFieldPath,
    ObjectState,
    ObjectStateRegistry,
    set_base_config_type,
)
from objectstate.lazy_factory import LazyDataclassFactory
from objectstate.scope_state import ScopeContextState, ScopeState
from pydantic import JsonValue

from toad import paths
from toad.settings_schema import SETTINGS, GlobalSettingsState, ToadSettings

from formbridge.forms.declared_fields import DeclaredField, FieldPath
from toad.core.link_context_changed import CoreEventStream
from toad.core.preference_events import PreferenceChanged
from toad.setting_declarations import Effect
from toad.sourced_state import ScopeLayerListener, SourcedState
import tempfile
import os


class AtomicWriteError(Exception):
    """An Atomic write failed."""

def write(path: str, content: str) -> None:
    """Write a file in an atomic manner.

    Args:
        filename: Filename of new file.
        content: Content to write.

    """
    path = os.path.abspath(path)
    dir_name = os.path.dirname(path) or "."
    temp_name: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            delete=False,
            dir=dir_name,
            prefix=f".{os.path.basename(path)}_tmp_",
        ) as temporary_file:
            temp_name = temporary_file.name
            temporary_file.write(content)
        os.replace(temp_name, path)  # Atomic on POSIX and Windows
    except Exception as error:
        raise AtomicWriteError(f"Failed to write {path!r}; {error}") from error
    finally:
        if temp_name is not None:
            Path(temp_name).unlink(missing_ok=True)



# ObjectState refuses to hold any object until a process-wide root type is
# named (ObjectState issue #44).
set_base_config_type(ToadSettings)


def raise_save_error(error: AtomicWriteError) -> None:
    raise error


def no_effect(field: DeclaredField) -> None:
    """Settings held outside an app change nothing but themselves."""


def scope_label(scope_id: str | None) -> str:
    """The plain name of the scope a provenance answer names."""
    return AgentSettingsScope.parse(scope_id or "").label


@dataclass(frozen=True)
class ScopeSettingsDocument:
    scope: str
    values: dict[str, JsonValue]


class ScopedSettingsState(SourcedState):
    """The read-facing rules shared by a stored scope and its viewed contexts."""

    @property
    @abstractmethod
    def edit_state(self) -> ScopeSettings:
        """The saved author that receives edits through this reader."""
        raise NotImplementedError

    @property
    def visual_scope_id(self) -> str:
        return self.edit_state.scope.scope_id

    @property
    def defaults(self) -> ScopeState:
        return self.edit_state.global_settings.state

    @staticmethod
    def lazy_settings_type(global_settings: SavedSettings) -> type:
        """The settings tree as a scope holds it, every field following the scope above until
        this one sets it: made once per settings class."""
        return LazyDataclassFactory.make_lazy_simple(type(global_settings.state.object_instance))

    @cached_property
    def editable_paths(self) -> frozenset[str]:
        return frozenset(path.value for path in self.parameter_structure.leaf_paths()
                         if self.admits(path.value))

    def admits(self, path: str) -> bool:
        if path not in self.parameters:
            return False
        field = self.field(path)
        return field.owner_type.admits_field(field.path.field_name, self.edit_state.scope)

    @cached_property
    def global_paths(self) -> frozenset[str]:
        """The settings this scope shows but may not hold: they apply everywhere."""
        return frozenset(path.value for path in self.parameter_structure.leaf_paths()) - self.editable_paths

    def source_text(self, path: str) -> str:
        if path in self.global_paths:
            return "Global setting · applies everywhere"
        if self.edit_state.parameters[path] is not None:
            return f"Override for {self.edit_state.scope.label}"
        return f"Inherited from {scope_label(self.get_resolved_field(path).source_scope)}"


class ScopeSettings(ScopedSettingsState):
    """One scope's explicit values; unassigned fields follow the scope above it. A setting no
    project, channel or thread may hold is the global one: writing it here writes global."""

    @property
    def edit_state(self) -> Self:
        return self

    def __init__(self, scope: AgentSettingsScope, parents: tuple[ScopeState, ...], global_settings: SavedSettings) -> None:
        self.scope, self.global_settings = scope, global_settings
        self.path = global_settings.path().parent / "scopes" / f"{scope.scope_id.replace(scope.separator, '.')}.json"
        super().__init__(self.lazy_settings_type(global_settings)(), scope_id=scope.scope_id, parents=parents)
        if self.path.exists():
            document = FieldCodec.decode(ScopeSettingsDocument, FieldCodec.parse(self.path.read_text("utf-8")))
            if document.scope != scope.scope_id:
                raise ValueError(f"{self.path} holds the settings of {document.scope!r}, not {scope.scope_id!r}")
            for path, encoded in document.values.items():
                if path not in self.editable_paths:
                    raise ValueError(f"{path} cannot be set for {scope.label}")
                setting = self.field(path)
                setting.edit(FieldCodec.decode(setting.annotation, encoded))
        self.mark_saved()
        # Register the saved author's identity; ScopeState owns its declared parent graph.
        ObjectStateRegistry.register(self)
        self.on_state_changed(self.save_changes)
        self.on_state_changed(self.apply_app_effects)

    def update_parameter(self, param_name: str, value: object) -> set[str]:
        if param_name in self.global_paths:
            changed = self.defaults.update_parameter(param_name, value)
            self.global_settings.save_sync()
            return changed
        if param_name not in self.editable_paths:
            raise ValueError(f"{param_name} cannot be set for {self.scope.label}")
        return super().update_parameter(param_name, value)

    def reset_parameter(self, param_name: str) -> None:
        if param_name in self.global_paths:
            self.defaults.reset_parameter(param_name)
            self.global_settings.save_sync()
            return
        super().reset_parameter(param_name)

    def changed_fields(self, paths: set[str]):
        """Each changed setting this scope may hold, with the effect its change has."""
        for path in sorted(paths & self.editable_paths):
            setting = self.field(path)
            if (effect := setting.metadata(Effect)) is not None:
                yield effect, setting

    def apply_app_effects(self, paths: set[str]) -> None:
        """A value this scope holds changed: what it does to the whole app happens now,
        whether or not a view of this scope is open."""
        applied: set[object] = set()
        for effect, setting in self.changed_fields(paths):
            if (key := effect.batch_key(setting)) not in applied:
                applied.add(key)
                effect.apply_in_scope(self.global_settings, setting)

    def save_changes(self, paths: set[str]) -> None:
        if not paths:
            return
        values = {path: FieldCodec.encode(value, self.field(path).annotation)
                  for path, value in self.get_current_values().items()
                  if path in self.editable_paths and value is not None}
        if not values:
            self.path.unlink(missing_ok=True)
        else:
            text = json.dumps(FieldCodec.encode(ScopeSettingsDocument(self.scope.scope_id, values)),
                              indent=2, allow_nan=False)
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write(str(self.path), text)
        self.mark_saved()

    def close(self) -> None:
        ObjectStateRegistry.unregister(self)
        super().close()


class ScopedSettingsContext(ScopeContextState[ScopeSettings], ScopedSettingsState):
    """A view's inherited reads, with edits owned by its one saved scope."""

    def __init__(
        self,
        author: ScopeSettings,
        *,
        scope_id: str,
        parents: tuple[ScopeState, ...],
    ) -> None:
        super().__init__(
            self.lazy_settings_type(author.global_settings)(),
            scope_id=scope_id,
            author=author,
            parents=parents,
        )


class SavedSettings(ExternalStore):
    """The settings in use, the file they are saved in, and what a change does.

    One ObjectState holds the values. `current` is the typed tree to read from,
    `set` and `toggle` change one setting, and the settings form edits the same
    state. `toad.json` holds every setting the user has set, including one that
    equals its default, and no others.
    """

    def __init__(
        self,
        raw: object = None,
        *,
        root: type[ToadSettings] = ToadSettings,
        applied: Callable[[DeclaredField], None] = no_effect,
        report_error: Callable[[AtomicWriteError], None] = raise_save_error,
    ) -> None:

        raw = {} if raw is None else raw
        self.root = FieldPath(root)
        self.state = GlobalSettingsState(FieldCodec.decode(root, raw), scope_id="")
        self.in_file = frozenset(self.keys_held("", raw))
        self.user_set = set(self.in_file)
        self.applied, self.report_error = applied, report_error
        self.events = CoreEventStream(self)
        self.save_lock = asyncio.Lock()
        self.open_edits: list[Callable[[], None]] = []
        self._scope_listeners: WeakSet[ScopeLayerListener] = WeakSet()
        self.state.on_resolved_changed(self.changed)

    # The values.

    @property
    def current(self) -> ToadSettings:
        return self.state.to_object()

    def set(self, path: FieldPath, value: object) -> None:
        setting = path.bind(self.state)
        setting.edit(value)
        self.user_set.add(setting.path)

    def toggle(self, path: FieldPath) -> None:
        setting = path.bind(self.state)
        setting.edit(not setting.value)

    # The scope chain: Global is this state; each project, channel and thread is a layer.

    @cached_property
    def opened_scopes(self) -> dict[AgentSettingsScope, ScopeSettings]:
        """Each project, channel and thread layer opened, by scope. Every scope whose
        settings carry saved overrides opens with the settings: a listing may need its values
        before any view of it does (a channel's own filters). Empty scope files are skipped."""
        opened: dict[AgentSettingsScope, ScopeSettings] = {}
        self.opened_scopes = opened
        directory = self.path().parent / "scopes"
        for path in sorted(directory.glob("*.json")):
            document = FieldCodec.decode(ScopeSettingsDocument, FieldCodec.parse(path.read_text("utf-8")))
            if not document.values:
                continue
            self.scope_settings(AgentSettingsScope.parse(document.scope).ancestry())
        return opened

    def add_scope_listener(self, listener: ScopeLayerListener) -> None:
        self._scope_listeners.add(listener)

    def remove_scope_listener(self, listener: ScopeLayerListener) -> None:
        self._scope_listeners.discard(listener)

    def prepare_scope_settings(self) -> None:
        """Set up, once, what every scope's settings are built from: its lazy settings class,
        each nested one, and their annotations, which the first instance validates against.
        That is class setup (190 ms on a phone's speed), and unprepared it was paid by the
        first view the reader opened."""
        ScopeSettings.lazy_settings_type(self)()

    def scope_settings(self, scopes: tuple[AgentSettingsScope, ...]) -> SourcedState:
        """The layer of the last scope in a chain from Global down, each layer above it opened
        first."""
        state: SourcedState = self.state
        created: list[AgentSettingsScope] = []
        for scope in scopes[1:]:
            if (layer := self.opened_scopes.get(scope)) is None:
                layer = self.opened_scopes[scope] = ScopeSettings(scope, (state,), self)
                created.append(scope)
            state = layer
        if created and self._scope_listeners:
            for scope in created:
                for listener in tuple(self._scope_listeners):
                    listener.scope_layer_opened(scope)
        return state

    def read_scope_state(
        self,
        scope: AgentSettingsScope,
        context: SettingsScopeContext,
    ) -> tuple[SourcedState | None, frozenset[AgentSettingsScope]]:
        """Resolve a read-only `SourcedState` for ``scope`` in ``context`` without allocating
        new `ScopeSettings` or `ScopedSettingsContext` `ObjectState` graphs when zero or one
        non-global scope in the parent graph carries overrides. Returns ``(None, graph)`` when
        two or more opened scopes must merge."""
        global_root = scope.ancestry()[0]
        opened = self.opened_scopes
        seen: set[AgentSettingsScope] = set()
        stack = [scope]
        active: list[AgentSettingsScope] = []
        while stack:
            current = stack.pop()
            if current == global_root or current in seen:
                continue
            seen.add(current)
            if current in opened:
                active.append(current)
            for parent in current.parent_scopes(context):
                if parent != global_root and parent not in seen:
                    stack.append(parent)
        graph = frozenset(seen)
        if not active:
            return self.state, graph
        if len(active) == 1:
            return opened[active[0]], graph
        return None, graph

    def scope_contexts(
        self,
        scope: AgentSettingsScope,
        context: SettingsScopeContext,
        *,
        context_id: str,
    ) -> dict[AgentSettingsScope, SourcedState]:
        """Build one view's read graph from Core, borrowing context-free saved authors."""
        states: dict[AgentSettingsScope, SourcedState] = {scope.ancestry()[0]: self.state}

        def state_for(target: AgentSettingsScope) -> SourcedState:
            if target not in states:
                author = cast(ScopeSettings, self.scope_settings(target.ancestry()))
                parents = tuple(state_for(parent) for parent in target.parent_scopes(context))
                states[target] = ScopedSettingsContext(
                    author,
                    scope_id=f"{context_id}:{target.scope_id}",
                    parents=parents,
                )
            return states[target]

        state_for(scope)
        return states

    def resolved_scope_settings(self, scopes: tuple[AgentSettingsScope, ...]) -> SourcedState:
        """The deepest opened layer in ``scopes``, falling back to Global without allocating."""
        opened = self.opened_scopes
        for scope in reversed(scopes[1:]):
            if scope in opened:
                return opened[scope]
        return self.state

    @staticmethod
    def visibility(state: ObjectState) -> RosterVisibility:
        """Which threads a channel list resolved at ``state`` shows."""
        return RosterVisibility(
            bool(SETTINGS.sidebar.show_stopped.bind(state).value),
            bool(SETTINGS.sidebar.show_archived.bind(state).value),
            bool(SETTINGS.sidebar.show_disconnected.bind(state).value),
        )

    def roster_visibility(self) -> RosterVisibility:
        """Which threads Core lists for the sidebar: every one some scope shows, since each
        channel then lists only what its own filters show."""
        shown = [self.visibility(state) for state in (self.state, *self.opened_scopes.values())]
        return RosterVisibility(
            any(each.stopped for each in shown),
            any(each.archived for each in shown),
            any(each.disconnected for each in shown),
        )

    @staticmethod
    def thread_sort_order(state: ObjectState) -> type[ThreadSort]:
        """The thread sort order resolved at ``state``."""
        return cast(type[ThreadSort], SETTINGS.sidebar.thread_sort.bind(state).value)

    # The sidebar arrangement store (ArrangementStore): one setting owns every terminal's
    # saved sidebar placements, and SidebarLayout reads and writes it only through these.

    def current_terminals(self):
        return self.current.layout.terminals

    def store_terminals(self, terminals) -> None:
        self.set(SETTINGS.layout.terminals, terminals)

    def _apply_fields(self, fields: Iterable[DeclaredField]) -> None:
        seen: set[object] = set()
        for setting in fields:
            if (effect := setting.metadata(Effect)) is None:
                continue
            key = effect.batch_key(setting)
            if key not in seen:
                seen.add(key)
                self.applied(setting)

    def changed(self, changed: builtins.set[str]) -> None:

        matched = [
            DeclaredField(self.state, path)
            for path in self.state.parameter_structure.leaf_paths()
            if any(path.contains_path(name) for name in changed)
        ]
        for setting in matched:
            self.user_set.add(setting.path)
        self._apply_fields(matched)
        for setting in matched:
            self.events.publish(PreferenceChanged(setting))

    def discard(self) -> None:
        """Go back to what the file holds."""
        self.state.restore_saved()
        self.user_set = set(self.in_file)

    # The file.

    @classmethod
    def path(cls) -> Path:
        return paths.get_config() / "toad.json"

    @classmethod
    def practice_opening(cls, files: FilesRequest, directory: Path) -> None:
        """An install must leave settings that this runtime can open.

        Planned reconciliation skips a file its carry will rewrite; the same
        opening check runs against the carried copy before live cutover.
        """
        resource, = cls.resources(files)
        path = files.location(resource)
        if path.exists():
            FieldCodec.decode(ToadSettings, FieldCodec.parse(path.read_text("utf-8")))

    def saved_keys(self, path: str) -> list[tuple[DottedFieldPath, str]]:
        """Each setting or group directly below `path`, with its key in the file.

        They share one owner record, so its class is resolved once for the level: resolving
        it again per field cost every launch 0.04 s of value resolution for the keys alone.
        """
        below = self.state.direct_parameter_paths(path)
        if not below:
            return []
        owner = DeclaredField(self.state, below[0]).owner_type
        keys = {declaration.name: key for declaration, key in FieldCodec.record_fields(owner)}
        return [(field, keys[field.field_name]) for field in below]

    def keys_held(self, path: str, raw: object) -> list[DottedFieldPath]:
        """The settings and groups a document read from the file has a key for."""
        if not isinstance(raw, dict):
            return []
        held = []
        for below, key in self.saved_keys(path):
            if key in raw:
                held += [below, *self.keys_held(below.value, raw[key])]
        return held

    def kept(self, path: str) -> dict[str, JsonValue]:
        """The part of the whole encoded tree that belongs in the file."""
        document: dict[str, JsonValue] = {}
        for below, key in self.saved_keys(path):
            if self.state.has_parameter_descendants(below.value):
                part = self.kept(below.value)
                if part or below in self.user_set:
                    document[key] = part
            elif below in self.user_set:
                field = DeclaredField(self.state, below)
                value = field.value
                field.validate(value)
                document[key] = FieldCodec.encode(value, field.annotation)
        return document

    def document(self) -> dict[str, JsonValue]:
        return self.kept("")

    @property
    def json(self) -> str:
        return json.dumps(self.document(), indent=4, allow_nan=False)

    @property
    def unsaved(self) -> bool:
        return self.state.is_raw_dirty or self.user_set != self.in_file

    def write(self, text: str) -> bool:
        try:
            write(str(self.path()), text)
        except AtomicWriteError as error:
            self.report_error(error)
            return False
        return True

    def written(self, text: str) -> None:
        """The file now holds this text; edits made while it was written stay unsaved."""
        if self.json == text:
            self.state.mark_saved()
            self.in_file = frozenset(self.user_set)

    def save_sync(self, force: bool = False) -> None:
        """Write now, before returning; what an open settings form holds is written too."""
        for commit in self.open_edits:
            commit()
        if force or self.unsaved:
            text = self.json
            if self.write(text):
                self.written(text)

    async def save(self, force: bool = False) -> None:
        for commit in self.open_edits:
            commit()
        async with self.save_lock:
            if force or self.unsaved:
                text = self.json
                if await asyncio.to_thread(self.write, text):
                    self.written(text)

    async def save_before_exit(self, exit: Callable[[], None]) -> None:
        """The app closes only when the file holds the settings in use."""
        await self.save()
        if not self.unsaved:
            exit()

    def apply_all(self) -> None:
        """Bring a starting app in line with every setting, firing each shared `Effect` once."""
        self._apply_fields(
            DeclaredField(self.state, path)
            for path in self.state.parameter_structure.leaf_paths()
        )

    def ensure_installation(self) -> bool:
        if self.current.anon_id:
            return False
        self.set(self.root.anon_id, str(uuid4()))
        self.save_sync()
        return True
