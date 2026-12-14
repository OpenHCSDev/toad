"""Model changes invoke the native sidebar capabilities they require."""

from __future__ import annotations

from abc import (
    ABC,
    abstractmethod,
)
from collections.abc import (
    Callable,
    Iterable,
    Mapping,
)
from dataclasses import dataclass
from typing import Protocol

from agent_comms.ui_model.sidebar import ChannelRowModel, SidebarModel

from toad.sidebar_contracts import GroupedSidebar, RelationshipMemberRows


class ChannelTimeRecorder(Protocol):
    """Sidebar state machine recording reconciled per-channel member sort-clock times."""

    def shown_channels(self, model: SidebarModel) -> Mapping[str, ChannelRowModel]: ...
    def record_channel_member_times(
        self, model: SidebarModel, channels: Mapping[str, ChannelRowModel]
    ) -> None: ...


class SidebarChange(ABC):
    """The changed model rows choose which native rows need work."""

    def record_member_times(self, sidebar: ChannelTimeRecorder, model: SidebarModel) -> None:
        """Record resolved channel sort-clock snapshots for channels reconciled by this change."""
        sidebar.record_channel_member_times(model, sidebar.shown_channels(model))

    def sync_sidebar(
        self,
        sidebar: GroupedSidebar,
        rows: Mapping[str, ChannelRowModel],
        *,
        reorder: bool,
        full_redraw: Callable[[], None],
    ) -> None:
        """Apply this change to a grouped sidebar: wholesale changes take ``full_redraw``."""
        full_redraw()

    @abstractmethod
    def apply_comms(self, sidebar: GroupedSidebar, rows: Mapping[str, ChannelRowModel]) -> None:
        ...

    @abstractmethod
    def apply_relationships(self, groups: Iterable[RelationshipMemberRows]) -> None:
        ...

    def apply_navigation(self, sidebar: GroupedSidebar) -> None:
        sidebar.navigation.apply()


class AllSidebarRows(SidebarChange):
    def apply_comms(self, sidebar: GroupedSidebar, rows: Mapping[str, ChannelRowModel]) -> None:
        sidebar.open_views = sidebar.find_open_views()
        with sidebar.reconcile_members():
            for name, group in sidebar.groups.items():
                group.present(rows[name])
                group.sync_members(frozenset(group.member_keys))

    def apply_relationships(self, groups: Iterable[RelationshipMemberRows]) -> None:
        for group in groups:
            group.sync_members(frozenset(group.member_keys))


class PartialSidebarChange(SidebarChange):
    """A change touching only a subset of rows; when order is unchanged, skip a full redraw."""

    def sync_sidebar(
        self,
        sidebar: GroupedSidebar,
        rows: Mapping[str, ChannelRowModel],
        *,
        reorder: bool,
        full_redraw: Callable[[], None],
    ) -> None:
        if reorder:
            full_redraw()
        else:
            self.apply_comms(sidebar, rows)


@dataclass(frozen=True)
class ChangedChannels(PartialSidebarChange):
    names: frozenset[str]

    def record_member_times(self, sidebar: ChannelTimeRecorder, model: SidebarModel) -> None:
        shown = sidebar.shown_channels(model)
        sidebar.record_channel_member_times(
            model, {name: shown[name] for name in self.names if name in shown}
        )

    def apply_comms(self, sidebar: GroupedSidebar, rows: Mapping[str, ChannelRowModel]) -> None:
        with sidebar.reconcile_members():
            for name in self.names:
                group = sidebar.groups.get(name)
                if group is not None:
                    group.sync_members(group.present(rows[name]))

    def apply_relationships(self, groups: Iterable[RelationshipMemberRows]) -> None:
        pass


@dataclass(frozen=True)
class ChangedThreads(PartialSidebarChange):
    names: frozenset[str]

    def record_member_times(self, sidebar: ChannelTimeRecorder, model: SidebarModel) -> None:
        """Thread-only repaints keep channel sort-clock snapshots for the next channel check."""

    def apply_comms(self, sidebar: GroupedSidebar, rows: Mapping[str, ChannelRowModel]) -> None:
        for group in sidebar.groups.values():
            group.repaint_members(self.names)

    def apply_relationships(self, groups: Iterable[RelationshipMemberRows]) -> None:
        for group in groups:
            changed = group.keys_for_threads(self.names)
            if changed:
                group.sync_members(changed=changed)


    def apply_navigation(self, sidebar: GroupedSidebar) -> None:
        pass
