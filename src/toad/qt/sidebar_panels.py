from __future__ import annotations

from PySide6.QtCore import QEvent, Qt
from PySide6.QtWidgets import QTreeWidgetItemIterator, QWidget
from agent_comms.ui_model.sidebar import ChannelRowModel
from toad.client.application import ClientApplication
from toad.client.bus_selection import BusListing, BusPickerHost, PickerRow
from toad.client.channel_scope import ConversationChannel
from toad.client.conversation import ConversationKind
from toad.client.menu_entry import MenuEntry
from toad.client.sidebar_lines import BusChoiceLine, FittedRowTree, StripHeadLine
from toad.qt.sidebar_tree import (
    ChannelLine,
    ChannelTreeSidebar,
    ConversationRows,
    GroupItem,
    HeldRowMenu,
    KeptLines,
    OpensExpandedItem,
    SidebarItem,
    SidebarSection,
)


class OpenSection(SidebarSection, OpensExpandedItem):
    """A titled section of rows that are not the sidebar model's (the buses, in the sidebar
    while it holds the window and in the bus switcher): open as the shared sidebar state says
    (`OpenSection`), so it stays as the reader left it however often it is drawn
    again."""

    @property
    def section_title(self) -> str:
        return self.key

    @property
    def sidebar_state(self):
        return self.treeWidget().window.sidebar_state

    def expansion_changed(self, expanded: bool) -> None:
        self.sidebar_state.set_welcome_section_open(self.section_title, expanded)

    def opens_expanded(self) -> bool:
        return self.sidebar_state.welcome_section_open(self.section_title)

    def members_toggled(self) -> None:
        self.sidebar_state.set_welcome_section_open(self.section_title, self.members_open)


class SelectedChannelLine(StripHeadLine, GroupItem, ChannelLine):
    """The selected channel's row, heading the bar under its composer."""

    def expansion_changed(self, expanded: bool) -> None:
        return None


class BusRow(BusChoiceLine, SidebarItem):
    """A bus the welcome lists (the shared `BusChoiceLine`, Textual's `BusOption`): a tap
    does what its choice says: switch onto a held bus, or ask a tailnet peer for a profile
    to its bus."""

    def __init__(self, choice: PickerRow) -> None:
        super().__init__()
        self.choice = choice
        self.key = self.choice.label()
        self.draw("", self.key, "", self.key)

    def activate(self, window: ClientApplication) -> None:
        self.choose(window)

    def activate_in_switcher(self, switcher, window: ClientApplication) -> None:
        switcher.hide_switcher()
        self.activate(window)

    async def menu_entries_in(self, listing: BusListing) -> tuple[MenuEntry, ...]:
        return self.choice.held_actions(listing)


class RowFittedTree(FittedRowTree, ConversationRows):
    """A `ConversationRows` tree sized to its visible rows, up to `most_rows` before scrolling."""

    _last_fit_key: tuple | None = None

    def bind_row_fitting(self) -> None:
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.itemExpanded.connect(self._on_tree_expansion_changed)
        self.itemCollapsed.connect(self._on_tree_expansion_changed)

    def _on_tree_expansion_changed(self, _item) -> None:
        self._last_fit_key = None
        self.fit_rows()

    def _fit_key(self) -> tuple:
        lines, at = [], QTreeWidgetItemIterator(self)
        while (line := at.value()) is not None:
            lines.append((line.isExpanded(), line.childCount()))
            at += 1
        return self.width(), self.topLevelItemCount(), tuple(lines)

    def fit_rows(self) -> None:
        """As tall as its shown lines, up to `most_rows` of them. Skips `doItemsLayout()`
        when width, item count and expansion state are unchanged — `ChannelActivitySidebar`
        fires on every bus observation, and unconditional `doItemsLayout()` was 4.7% of
        Pixel 8a's UI thread while scrolling."""
        key = self._fit_key()
        if key == self._last_fit_key and self.height() > 0:
            return
        self._last_fit_key = key
        self.doItemsLayout()
        heights, item = [], self.topLevelItem(0)
        while item is not None and len(heights) <= self.most_rows:
            heights.append(self.visualItemRect(item).height())
            item = self.itemBelow(item)
        target_height = sum(heights) + 2 * self.frameWidth()
        if self.height() != target_height:
            self.setFixedHeight(target_height)

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._last_fit_key = None

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.fit_rows()


class QtSidebarBuses(BusListing, RowFittedTree):
    """The buses this machine can open, under the bus line while the comms sidebar holds the
    window, as Textual's `SidebarBuses`: the rows the welcome page listed, in the first screen
    (above the search and the comms tree, which can list every thread). Its own tree, sized
    to its rows, so a long list of threads never pushes it out of sight. A Qt client is
    always remote, so this machine's own bus is not listed; a held finger on a saved one
    offers to forget it (`BusRow.held_actions`)."""

    most_rows = 6
    """Rows shown before the list scrolls: a tailnet's buses, without taking the screen."""

    def __init__(self, window: ClientApplication) -> None:
        super().__init__(window)
        self.held_menu = HeldRowMenu(self, self)
        self.bind_row_fitting()
        self.relist()

    def picker_host(self) -> BusPickerHost:
        return self.window

    def say_failure(self, reason: str) -> None:
        self.window.show_warning(reason, "Tailnet buses")

    def show_rows(self, rows: tuple[PickerRow, ...]) -> None:
        def draw(top: KeptLines) -> None:
            with top.group(OpenSection(self.buses_title)) as section:
                for choice in rows:
                    section.keep(BusRow(choice))
        self.redraw(draw)
        self.fit_rows()


class ChannelActivitySidebar(ConversationChannel, RowFittedTree, ChannelTreeSidebar):
    """The active bar under a channel's composer: reuses the exact same `ChannelTreeSidebar`
    widget abstraction as the All channels bar, scoped to only the currently selected
    channel's tree (its header with unread badge & sort control, expanding to live member
    `ThreadLine`s with waving names, tap-to-open, and right-click/long-press menus)."""

    def __init__(self, window: ClientApplication, conversation: ConversationKind,
                 parent: QWidget | None = None) -> None:
        super().__init__(window, parent)
        self.conversation = conversation
        self.bind_row_fitting()
        access = window.coordination_access
        access.sidebar_views.add(self)
        access.observation.observed().show_sidebar(self)

    def channel_line(self, name: str, channel: ChannelRowModel, counts) -> ChannelLine:
        return SelectedChannelLine.of(name, channel, counts=counts)

    def accepts_observation(self) -> bool:
        parent = self.parentWidget()
        return parent is not None and parent.isVisible()

    def fit_rows(self) -> None:
        super().fit_rows()
        self.model_state.fit_panel_visibility(self)

    def after_sync(self) -> None:
        self.fit_rows()

    def after_present(self) -> None:
        self.fit_rows()

    def close_activity(self) -> None:
        self.stop_showing()
        self.retire_all()
