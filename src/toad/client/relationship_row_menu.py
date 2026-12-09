"""Shared menu-item source for sidebar relationship/conversation rows.

The one place both frontends read the row menu's labels + runs from. Previously
Textual's `widgets/thread_comms.show_row_menu` handrolled
`[(open_fn, "Open"), (copy_fn, "Copy name")]` inline, and Qt's
`ConversationRow.held_actions` returned `()`, so the two menus diverged — Tristan
could long-press on Textual and get Open/Copy, long-press on Qt and get nothing.
The polymorphism rule is "two items that must stay the same live in one owner":
this module IS that owner for the base row menu.

Row-specific commands (view-local commands via `CommandCatalog`) already pass
through `widgets/sidebar_tree.TargetMenuTree.show_row_menu` which is already
polymorphic via `row_menu_context(row)`. This helper covers the simpler
Open/Copy case that shares no catalog.
"""

from __future__ import annotations

from abc import ABC
from collections.abc import Callable
from dataclasses import dataclass

from agent_comms.registry.relationship_store import (
    NamedEntry,
    PersonEntry,
    RelationshipEntryPresenter,
    UnavailableEntry,
)
from agent_comms.registry.relationships import RelationshipEntry
from agent_comms.registry.thread_views import ThreadView

from toad.client.menu_entry import MenuEntry
from toad.navigation_target import NavigationTarget, ThreadTarget


class EntryNavigation(RelationshipEntryPresenter[NavigationTarget]):
    """Where a relationship row opens: the person's own thread, else the target it names."""

    def person(self, entry: PersonEntry, person: ThreadView) -> NavigationTarget:
        return ThreadTarget(person.thread.name)

    def named(self, entry: NamedEntry) -> NavigationTarget:
        return NavigationTarget.named(entry.target)

    def unavailable(self, entry: UnavailableEntry) -> NavigationTarget:
        return NavigationTarget.named(entry.target)


def entry_target(entry: RelationshipEntry) -> NavigationTarget:
    """Both frontends' Comms rows open here (Textual's `RelationshipRow`, Qt's
    `QtThreadCommsPanel`)."""
    return entry.present(EntryNavigation())


class RowOpenAction(ABC):
    """Optional open callback for an openable sidebar conversation row."""

    def menu_entries_for_row(self, items: list[MenuEntry]) -> None:
        pass


@dataclass(frozen=True)
class AbsentRowOpenAction(RowOpenAction):
    """Absent `RowOpenAction` carrying no value."""


@dataclass(frozen=True)
class HeldRowOpenAction(RowOpenAction):
    """Held `RowOpenAction` carrying its present value."""

    value: Callable[[], object]

    def menu_entries_for_row(self, items: list[MenuEntry]) -> None:
        items.append(MenuEntry(label='Open', run=self.value))


def menu_entries_for_row(
    target_name: str,
    *,
    copy: Callable[[str], object],
    open_callback: RowOpenAction,
) -> tuple[MenuEntry, ...]:
    """Open/Copy entries for a sidebar conversation row.

    `open_callback=None` means the row is currently unopenable (Textual's
    `row.available == False`). `copy` is the clipboard callback from whatever
    object owns it (Textual app, Qt app) — a bare function kept toolkit-neutral
    so the helper itself doesn't import either frontend.
    """
    items: list[MenuEntry] = []
    open_callback.menu_entries_for_row(items)
    items.append(MenuEntry(label="Copy name", run=lambda: copy(target_name)))
    return tuple(items)
