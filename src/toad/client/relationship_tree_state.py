"""Toolkit-neutral per-session UI state the thread-comms sidebar keeps between view binds.

Both Textual's `ThreadCommsSidebar` and Qt's `QtThreadCommsPanel` keep this across tab
switches so a conversation reopens with its last-selected row and its group-expansion state,
rather than resetting each time.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import ClassVar

from agent_comms.registry.relationship_store import (
    NamedEntry,
    PersonEntry,
    RelationshipEntryPresenter,
    UnavailableEntry,
)
from agent_comms.registry.relationships import (
    RelationshipEntry,
    ShadowingRelationshipGroup,
    CommsRelationshipSnapshot,
)
from agent_comms.registry.thread_views import ThreadView
from agent_comms.ui_model.sidebar import ThreadRowModel

from toad.client.menu_entry import MenuEntry
from toad.client.panel_source import PanelSource
from toad.client.row_age_refresh import RowAgeRefresh
from toad.sidebar_rows import RowAge
from toad.client.relationship_row_menu import entry_target


class ShadowEligibility(RelationshipEntryPresenter[bool]):
    """Only a live thread whose role runs work can be shadowed."""

    def person(self, entry: PersonEntry, person: ThreadView) -> bool:
        return bool(person.thread.role.executor(person.thread))

    def named(self, entry: NamedEntry) -> bool:
        return False

    def unavailable(self, entry: UnavailableEntry) -> bool:
        return False


class RelationshipEntryModelPresenter[T](RelationshipEntryPresenter[T]):
    """Resolve a relationship entry's live thread model when the sidebar holds the same incarnation."""

    @abstractmethod
    def thread_rows(self) -> Mapping[str, ThreadRowModel]: ...

    @abstractmethod
    def person_with_model(self, entry: PersonEntry, model: ThreadRowModel) -> T: ...

    @abstractmethod
    def person_without_model(self, entry: PersonEntry, person: ThreadView) -> T: ...

    def person(self, entry: PersonEntry, person: ThreadView) -> T:
        rows = self.thread_rows()
        name = person.thread.name
        if name in rows and rows[name].incarnation == person.thread.incarnation:
            return self.person_with_model(entry, rows[name])
        return self.person_without_model(entry, person)


@dataclass(frozen=True)
class NoRangeAnchor:
    """Before any row is navigated nothing anchors a shift-range; this identity names no row."""


@dataclass
class RelationshipTreeState:
    expanded: dict[type, bool] = field(default_factory=dict)
    selected: tuple[type, str] | NoRangeAnchor = NoRangeAnchor()
    selected_targets: tuple[tuple[type, str], ...] = ()


@dataclass(frozen=True)
class ShadowToggleOption:
    """Optional shadow/backseat action for a relationship row."""

    def menu_entries(self, run: Callable[[str, bool], object]) -> tuple[MenuEntry, ...]:
        return ()


NO_SHADOW_TOGGLE = ShadowToggleOption()


@dataclass(frozen=True)
class ShadowToggle(ShadowToggleOption):
    """A concrete shadow/backseat toggle bound to one target thread."""

    label: str
    enabled: bool
    target: str

    def menu_entries(self, run: Callable[[str, bool], object]) -> tuple[MenuEntry, ...]:
        return (
            MenuEntry(
                label=self.label,
                run=lambda target=self.target, enabled=self.enabled: run(target, enabled),
            ),
        )


class RelationshipPanel(RowAgeRefresh, PanelSource):
    """The thread sidebar's Comms panel as both frontends hold it: Textual's
    `ThreadCommsSidebar` and Qt's `QtThreadCommsPanel` inherit this. It keeps each thread's
    tree state across binds, says what the rows were read from, re-reads relationships before
    opening a row, and warns on a stale entry or wrong bus."""

    wrong_bus_warning = "This view is on a different bus — switch to that bus to open it."
    changed_entry_warning = "This item changed — refreshed the list."
    snapshot_cache_limit = 32

    _states: dict
    _snapshots: dict
    _snapshot: CommsRelationshipSnapshot | None
    _snapshot_identity: object
    _revision: object

    def init_relationship_panel(self, states: dict | None = None) -> None:
        self._states = {} if states is None else states
        self._snapshots = {}
        self._snapshot = None
        self._snapshot_identity = None
        self._revision = None

    def row_ages(self) -> Iterable[RowAge]:
        if self._snapshot is None:
            return ()
        return (RowAge.of(entry.sort_timestamp) for group in self._snapshot.groups
                for entry in group.entries.values())

    def paint_row_ages(self) -> None:
        if self._snapshot is not None:
            self.reapply_unchanged_snapshot(self._snapshot)

    def cached_relationship_snapshot(self, identity) -> CommsRelationshipSnapshot | None:
        cached = self._snapshots.get(identity)
        if cached is None:
            return None
        self._revision, snapshot = cached
        self._snapshot_identity = identity
        self._snapshot = snapshot
        return snapshot

    def record_relationship_snapshot(
        self, identity, revision: object, snapshot: CommsRelationshipSnapshot
    ) -> None:
        self._snapshot_identity = identity
        self._revision = revision
        self._snapshot = snapshot
        self._snapshots[identity] = (revision, snapshot)
        if len(self._snapshots) > self.snapshot_cache_limit:
            self._snapshots.pop(next(iter(self._snapshots)))

    def clear_relationship_snapshot(self) -> None:
        self.stop_row_ages()
        self._snapshot = None
        self._snapshot_identity = None
        self._revision = None

    def reapply_unchanged_snapshot(self, snapshot: CommsRelationshipSnapshot) -> None:
        """Frontend hook when wire revision matches the cached snapshot."""

    async def apply_relationship_snapshot(
        self, snapshot: CommsRelationshipSnapshot, *, still_current: Callable[[], bool]
    ) -> None:
        raise NotImplementedError

    async def refresh_relationship_owner(
        self,
        access,
        preparation,
        identity,
        *,
        still_current: Callable[[], bool],
    ) -> None:
        """Read ``identity``'s wire revision and relationships once, caching across tabs."""
        service = await self.observed_source(access, preparation, identity.root_path)
        if service is None or not still_current():
            return
        revision = await preparation.run_thread(service.wire_revision)
        if not still_current():
            return
        if identity == self._snapshot_identity and revision == self._revision:
            if self._snapshot is not None:
                self.reapply_unchanged_snapshot(self._snapshot)
                self.schedule_row_ages()
            return
        snapshot = await preparation.run_thread(service.relationships, identity.relationship_name())
        if not still_current():
            return
        self.record_relationship_snapshot(identity, revision, snapshot)
        await self.apply_relationship_snapshot(snapshot, still_current=still_current)
        if still_current():
            self.schedule_row_ages()

    @property
    def view_state(self) -> RelationshipTreeState:
        return self._states.setdefault(self.source_identity, RelationshipTreeState())

    @staticmethod
    def context_line(snapshot) -> str:
        """What the rows were read from. The panel's head already names the thread."""
        window = f"From the last {snapshot.history_messages} messages"
        return f"{window} · recent window" if snapshot.history_limited else window

    @staticmethod
    def context_tooltip(snapshot) -> str:
        return snapshot.incoming_basis

    DEFAULT_SHADOW_BUTTON_LABEL: ClassVar[str] = "Shadow ▾"

    @staticmethod
    def shadowed_targets(snapshot: CommsRelationshipSnapshot) -> frozenset[str]:
        group = snapshot.groups_by_type.get(ShadowingRelationshipGroup)
        return frozenset(group.entries) if group is not None else frozenset()

    @classmethod
    def shadow_button_label(cls, snapshot: CommsRelationshipSnapshot) -> str:
        count = len(cls.shadowed_targets(snapshot))
        return f"Shadowing {count} ▾" if count else cls.DEFAULT_SHADOW_BUTTON_LABEL

    @staticmethod
    def _can_shadow_entry(snapshot: CommsRelationshipSnapshot, entry: RelationshipEntry) -> bool:
        return entry.target != snapshot.owner and entry.present(ShadowEligibility())

    @classmethod
    def _shadow_toggle(
        cls,
        snapshot: CommsRelationshipSnapshot,
        entry: RelationshipEntry,
    ) -> ShadowToggleOption:
        if entry.target in cls.shadowed_targets(snapshot):
            return ShadowToggle("Stop shadowing", False, entry.target)
        if cls._can_shadow_entry(snapshot, entry):
            return ShadowToggle("Shadow / backseat", True, entry.target)
        return NO_SHADOW_TOGGLE

    def relationship_extra_entries(self, line) -> tuple[MenuEntry, ...]:
        return self.source_identity.relationship_extra_entries(self, line)

    def thread_relationship_extra_entries(self, line) -> tuple[MenuEntry, ...]:
        snapshot = self._snapshot
        entry = line.entry
        if snapshot is None or entry is None:
            return ()
        return self._shadow_toggle(snapshot, entry).menu_entries(self._run_shadow_toggle)

    @classmethod
    def shadow_picker_entries(
        cls,
        snapshot: CommsRelationshipSnapshot,
        candidates: tuple[str, ...],
        on_toggle: Callable[[str, bool], object],
    ) -> tuple[MenuEntry, ...]:
        shadowed = cls.shadowed_targets(snapshot)
        active = tuple(
            MenuEntry(
                label=f"✓ {name} (stop shadowing)",
                run=lambda target=name: on_toggle(target, False),
            )
            for name in sorted(shadowed)
        )
        available = tuple(
            MenuEntry(
                label=f"Shadow {name}",
                run=lambda target=name: on_toggle(target, True),
            )
            for name in candidates
            if name not in shadowed
        )
        return (*active, *available)

    async def toggle_shadow(self, access, preparation, target: str, enabled: bool) -> None:
        """Toggle an event-driven backseat shadow watch on Core and refresh this panel."""
        if (identity := self.thread_identity.bound_owner()) is None:
            self.notify_comms_warning(self.thread_identity.detached_status())
            return
        service = await self.observed_source(access, preparation, identity.root_path)
        if service is None:
            return
        await preparation.run_thread(service.set_shadow, identity.thread_name(), target, enabled)
        if identity == self.thread_identity:
            self.refresh_after_changed_entry()

    async def read_shadow_picker(
        self,
        access,
        preparation,
        on_toggle: Callable[[str, bool], object],
    ) -> tuple[MenuEntry, ...]:
        """Read live peer agent threads and build toggleable shadow-watch menu entries."""
        if (identity := self.thread_identity.bound_owner()) is None:
            return ()
        service = await self.observed_source(access, preparation, identity.root_path)
        if service is None:
            return ()
        owner = identity.thread_name()
        snapshot = await preparation.run_thread(service.relationships, owner)
        candidates = await preparation.run_thread(service.shadow_candidates, owner)
        return self.shadow_picker_entries(snapshot, candidates, on_toggle)

    async def offer_shadow_picker(
        self,
        access,
        preparation,
        on_toggle: Callable[[str, bool], object],
        offer_entries: Callable[[tuple[MenuEntry, ...]], object],
    ) -> None:
        entries = await self.read_shadow_picker(access, preparation, on_toggle)
        if not entries:
            self.notify_comms_warning("No other agent threads available to shadow.")
            return
        offer_entries(entries)

    def notify_comms_warning(self, message: str) -> None:
        raise NotImplementedError

    def refresh_after_changed_entry(self) -> None:
        raise NotImplementedError

    def select_relationship_target(self, target) -> None:
        raise NotImplementedError

    def open_relationship_target(self, access, target) -> None:
        if not self.source_identity.belongs_to_wire(access.observation.observed().root):
            self.notify_comms_warning(self.wrong_bus_warning)
            return
        self.select_relationship_target(target)

    async def open_current_relationship(
        self,
        access,
        preparation,
        group,
        entry,
        *,
        still_current: Callable[[], bool] | None = None,
    ) -> None:
        """Open the relationship as it stands now: the list read again, and a relationship
        that changed since it was drawn is not opened."""
        if not entry.available or (identity := self.source_identity.bound_owner()) is None:
            return
        is_current = (
            (lambda: identity == self.source_identity.bound_owner())
            if still_current is None else still_current
        )
        if not is_current():
            return
        service = await self.observed_source(access, preparation, identity.root_path)
        if service is None or not is_current():
            return
        snapshot = await preparation.run_thread(
            service.relationships, identity.relationship_name()
        )
        if not is_current():
            return
        current = snapshot.current_entry(group, entry)
        if current is None:
            self.notify_comms_warning(self.changed_entry_warning)
            self.refresh_after_changed_entry()
            return
        self.open_relationship_target(access, entry_target(current))
