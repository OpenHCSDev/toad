"""Shared sidebar-search filter state.

Both frontends' sidebars show a text input that narrows the channel / thread rows
to names matching the typed text. Before this owner existed Textual's `SideBar`
carried a `search: reactive("")` attribute and Qt had no filter at all, so the
two frontends disagreed by construction. This class is the single owner of the
match decision and the current text; Textual's `SideBar.search` reactive and
Qt's `QLineEdit` both write through it, and every listing (Textual's
`SidebarGroup.sync_members`, Qt's `Sidebar.draw_lines`)
reads through `matching` (which ranks what `matches`) instead of comparing text itself. A new frontend never
reimplements the match rule; it hands the filter a row name and asks.

The class is toolkit-neutral (no Textual, no Qt, no reactive); subscribers are a
plain callable list so the Qt side can repaint and the Textual side can bridge
the shared owner to its reactive watchers.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Collection, Iterable
from typing import ClassVar

from agent_comms.messaging.display_order import ThreadSort
from agent_comms.ui_model.sidebar import ChannelRowModel, SidebarModel
from metaclass_registry import AbstractHooksMeta
from ui_theme.scheme import ForegroundColour, PrimaryColour, SidebarToneColour, ThemeColour

from toad.client.theme_tones import (
    InputPlaceholderToneColour,
    SidebarHeaderToneColour,
    SidebarSearchBorderToneColour,
)


class SidebarFilter:
    """Owns the current sidebar search text and the row-match decision. Instances
    are per-sidebar, not global: a frontend that shows two sidebars gives each
    its own filter so typing in one does not narrow the other.
    """

    def __init__(self) -> None:
        self._text: str = ""
        self._subscribers: list[Callable[[str], None]] = []

    @property
    def text(self) -> str:
        return self._text

    @text.setter
    def text(self, value: str) -> None:
        normalized = value or ""
        if normalized == self._text:
            return
        self._text = normalized
        for subscriber in tuple(self._subscribers):
            subscriber(normalized)

    def clear(self) -> None:
        self.text = ""

    def set_text(self, value: str) -> None:
        self.text = value

    def subscribe(self, callback: Callable[[str], None]) -> None:
        """Called with the new text whenever `text` changes; also implicitly whenever
        a frontend repaints (callers may pull `text` directly for that path). A fresh
        subscriber is NOT called with the current text — the caller knows what state
        it started from. The list is a plain list so unsubscribing (if ever needed)
        is just `_subscribers.remove(callback)`; no listener carries weak refs because
        subscriber lifetimes match the sidebar's."""
        self._subscribers.append(callback)

    def matches(self, name: str) -> bool:
        """The one match decision. Both frontends ask this question of the filter
        instead of comparing text themselves. Case-insensitive substring; an empty
        filter matches everything."""
        if not self._text:
            return True
        return self._text.casefold() in name.casefold()

    def matching[T](self, items: Iterable[T], name: Callable[[T], str] = str) -> tuple[T, ...]:
        """The listing both frontends draw: the ``items`` whose ``name`` matches, the name
        typed exactly first, then names that start with it, then the rest, each in the
        order given. Typing `claude-a` puts the live `claude-a` above every `claude-a…`
        fork it is a prefix of."""
        listed = [item for item in items if self.matches(name(item))]
        if not self._text:
            return tuple(listed)
        typed = self._text.casefold()

        def rank(item: T) -> int:
            folded = name(item).casefold()
            return 0 if folded == typed else 1 if folded.startswith(typed) else 2

        return tuple(sorted(listed, key=rank))


class ChannelMemberTimesSource:
    """Contract for a sidebar filter/state that computes sort-synced member times per channel."""

    def channel_member_times(self, model, channel):
        raise NotImplementedError


class SearchedChannels(ChannelMemberTimesSource):
    """A tree of channels listed through its own `SidebarFilter`. A channel stays while its name
    matches or any of its members does: hiding one whose only match is a buried thread would
    hide the thread too."""

    filter: SidebarFilter

    def channel_thread_sort(self, name: str) -> type[ThreadSort]:
        """The resolved member sort order for channel ``name``."""
        raise NotImplementedError

    def keeps_channel(self, name: str, matching_members: Collection[str]) -> bool:
        return self.filter.matches(name) or bool(matching_members)

    def listed_members(self, model: SidebarModel, name: str, channel: ChannelRowModel) -> tuple[str, ...]:
        """The threads channel ``name`` lists: of the rows Core sent, those its own filters
        show (`ChannelListSettings`, set for every channel or for this one), ordered by its
        resolved `thread_sort` with pinned members first. Every tree that draws channels
        belongs to an app (``self.app``) that answers them."""
        snapshot = model.observation.require_snapshot()
        app = self.app
        visibility = app.channel_visibility(name)
        threads = snapshot.threads
        order = app.channel_thread_sort(name)
        pins = channel.pinned_members
        sent = snapshot.last_sent
        members = [member for member in channel.members if threads[member].status.in_view(visibility)]
        members.sort(key=lambda member: (
            member not in pins,
            order.key(member, threads[member].thread.created_at,
                      threads[member].activity.timestamp,
                      sent.get(member, 0)),
        ))
        return tuple(members)

    def member_sort_time(self, model: SidebarModel, channel_name: str, member: str) -> float:
        """The member's timestamp on ``channel_name``'s resolved ``thread_sort`` clock."""
        snapshot = model.observation.require_snapshot()
        thread = snapshot.threads[member]
        return float(
            self.channel_thread_sort(channel_name).timestamp(
                thread.thread.created_at,
                thread.activity.timestamp,
                snapshot.last_sent.get(member, 0.0),
            )
        )

    def channel_member_times(self, model: SidebarModel, channel: ChannelRowModel) -> dict[str, float]:
        """Each listed member's timestamp on ``channel``'s resolved ``thread_sort`` clock."""
        snapshot = model.observation.require_snapshot()
        threads = snapshot.threads
        order = self.channel_thread_sort(channel.name)
        sent = snapshot.last_sent
        return {
            member: float(
                order.timestamp(
                    threads[member].thread.created_at,
                    threads[member].activity.timestamp,
                    sent.get(member, 0.0),
                )
            )
            for member in channel.members
            if member in threads
        }


class SidebarSearchField(metaclass=AbstractHooksMeta):
    """The sidebar's search input as a frontend draws it: Textual's `SidebarSearch` and Qt's
    `QtSidebarSearch` both inherit this. It declares the placeholder, the shared colour roles
    for both toolkits, and clearing the field (Escape on both)."""

    search_placeholder: ClassVar[str] = "Search"
    search_header_tone: ClassVar[type[ThemeColour]] = SidebarHeaderToneColour
    search_background_colour: ClassVar[type[ThemeColour]] = SidebarToneColour
    search_foreground_colour: ClassVar[type[ThemeColour]] = ForegroundColour
    search_placeholder_colour: ClassVar[type[ThemeColour]] = InputPlaceholderToneColour
    search_border_colour: ClassVar[type[ThemeColour]] = SidebarSearchBorderToneColour
    search_focus_border_colour: ClassVar[type[ThemeColour]] = PrimaryColour

    @property
    @abstractmethod
    def search_text(self) -> str:
        """The text in the field."""

    @abstractmethod
    def show_search(self, text: str) -> None:
        """Put ``text`` in the field."""

    def clear_search(self) -> None:
        self.show_search("")


class MemberSearchField(SidebarSearchField):
    """The search of a bar's channel tree: shown while the channel is open, it narrows the
    channel's members, and closing the channel clears it."""

    search_placeholder = "Search threads"

    @property
    @abstractmethod
    def channel_open(self) -> bool:
        """Whether the tree shows its channel's members now."""

    @abstractmethod
    def show_field(self, shown: bool) -> None:
        """Show or hide the field."""

    def follow_channel(self) -> None:
        shown = self.channel_open
        if not shown:
            self.clear_search()
        self.show_field(shown)
