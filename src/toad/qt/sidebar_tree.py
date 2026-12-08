"""The Qt sidebar's tree of lines: the items, the trees that hold them and the channel tree
(`ChannelTreeSidebar`) the All bar and the bars beside a composer share."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
import shiboken6
from contextlib import contextmanager
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import ClassVar, Self
from functools import cached_property, partial
from agent_comms.messaging.channel_targets import ChannelSelection, NoChannel, OneChannel
from agent_comms.display_order import ThreadSort
from agent_comms.ui_model.sidebar import ChannelRowModel, SidebarModel
from PySide6.QtCore import (
    QEvent,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QRect,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QPainter,
    QPolygonF,
)
from PySide6.QtWidgets import (
    QHeaderView,
    QStyleOptionViewItem,
    QStyledItemDelegate,
    QTreeWidget,
    QTreeWidgetItem,
    QTreeWidgetItemIterator,
    QWidget,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.shared.list_item_delegate import LAYOUT_ROLE, MultilinePreviewItemDelegate
from pyqt_reactive.widgets.shared.styled_text_layout import Segment, StyledTextLayout
from toad.client.line_blocks import MutedRole
from toad.qt.menu import QtMenu
from toad.qt.sidebar_panel import QtSidebarSearch
from toad.qt.hints import QtCallbackHintTarget, QtHintTargetSource
from ui_theme.scheme import AlternateRowToneColour, SidebarToneColour, ThemeColour
from toad.client.channel_scope import ConversationChannel
from toad.client.theme_tones import ScrollbarTones, WorkspaceTabTones
from toad.qt.workspace_frame import QtWorkspaceHosted
from toad.client.application import ClientApplication
from toad.client.application_actions import MenuActionRun, NewSessionControl
from toad.client.bus_selection import BusListing, BusPickerHost, PickerRow
from toad.client.conversation import ConversationKind
from toad.client import platform as toad_platform
from toad.client.sidebar_models import UnpaintedChannel
from toad.client.sidebar_lines import (
    BusChoiceLine,
    DetailedLine,
    FittedRowTree,
    HeaderLine,
    LineMenuTree,
    MemberGroupLine,
    RowTree,
    SidebarStatusLine,
    StripHeadLine,
    TargetLine,
    TreeDisclosure,
    WelcomeSectionLine,
)
from toad.keyed_rows import KeyedRows
from toad.setting_choices import UnreadCount
from toad.sidebar_rows import (
    ChannelLineText,
    ChannelRowFace,
    ThreadActionStatus,
    ThreadLineText,
    ThreadRowFace,
)
from toad.sidebar_changes import AllSidebarRows, SidebarChange
from toad.sidebar_contracts import ChannelGroupRows, FindsOpenViews, NavigationRefresh
from contextlib import nullcontext
from toad.client.sidebar_state import SidebarStateMachine
from toad.client.sidebar_filter import MemberSearchField, SearchedChannels, SidebarFilter
from toad.navigation_target import KnownThreadTarget, NavigationTarget, channel_target
from toad.client.menu_entry import MenuEntry
from toad.qt.channel_sort import QtChannelSortControl
from toad.qt.name_wave import PaintedRowTone, QtClockedWave, QtNameWaveDelegate
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap, scaled_px


def _scrollbar_qss(
    renderer: QtLineRenderer,
    *,
    selector: str = "QScrollBar",
    scale: int = 100,
    fixed_thickness: bool = True,
) -> str:
    """Shared scrollbar stylesheet matching Textual's `$scrollbar-*` tokens across Qt."""
    track = renderer.theme(ScrollbarTones.track_colour)
    thumb = renderer.theme(ScrollbarTones.thumb_colour)
    hover = renderer.theme(ScrollbarTones.hover_colour)
    active = renderer.theme(ScrollbarTones.active_colour)
    min_thumb = scaled_px(24, scale)
    size_qss = ""
    if fixed_thickness:
        thick = scaled_px(12, scale)
        size_qss = (
            f"{selector}:vertical {{ width: {thick}px; }}"
            f"{selector}:horizontal {{ height: {thick}px; }}"
        )
    modality = toad_platform.host.input_modality
    return (
        f"{selector}:vertical, {selector}:horizontal {{"
        f" background-color: {track}; border: none; margin: 0px; }}"
        + size_qss
        + f"{selector}::handle:vertical, {selector}::handle:horizontal {{"
        f" background-color: {thumb}; border: none; border-radius: 0px;"
        f" min-width: {min_thumb}px; min-height: {min_thumb}px; }}"
        + modality.hover_rule(
            f"{selector}::handle:vertical:hover, {selector}::handle:horizontal:hover {{"
            f" background-color: {hover}; }}"
        )
        + f"{selector}::handle:vertical:pressed, {selector}::handle:horizontal:pressed {{"
        f" background-color: {active}; }}"
        f"{selector}::add-line:vertical, {selector}::sub-line:vertical,"
        f"{selector}::add-line:horizontal, {selector}::sub-line:horizontal {{"
        f" width: 0px; height: 0px; background-color: {track}; border: none; }}"
        f"{selector}::add-page:vertical, {selector}::sub-page:vertical,"
        f"{selector}::add-page:horizontal, {selector}::sub-page:horizontal {{"
        f" background-color: {track}; border: none; }}"
        f"QAbstractScrollArea::corner {{ background-color: {track}; }}"
    )


class SidebarStatusText(ABC):
    """Optional status text to display on or clear from a sidebar StatusSection."""

    @abstractmethod
    def apply_to_status_section(self, root: QTreeWidgetItem, owner: StatusSection) -> None:
        ...

    @classmethod
    def from_optional(cls, value: str | None) -> SidebarStatusText:
        return AbsentSidebarStatusText() if value is None else HeldSidebarStatusText(value)


@dataclass(frozen=True)
class AbsentSidebarStatusText(SidebarStatusText):
    """Absent `SidebarStatusText` carrying no value."""

    def apply_to_status_section(self, root: QTreeWidgetItem, owner: StatusSection) -> None:
        root.takeChild(root.indexOfChild(owner))


@dataclass(frozen=True)
class HeldSidebarStatusText(SidebarStatusText):
    """Held `SidebarStatusText` carrying its present value."""

    value: str

    def apply_to_status_section(self, root: QTreeWidgetItem, owner: StatusSection) -> None:
        title, detail = owner.status_rows(self.value)
        owner.draw('', title, detail, self.value)


class SidebarItem(DetailedLine, PaintedRowTone, QTreeWidgetItem):
    """One line of the sidebar tree, the shared `DetailedLine` (Textual's `DetailedRow`):
    its title after its status prefix, its detail indented under it; a tap activates it."""

    key: str
    animation: object | None = None
    drawn: tuple[str, str, str, str] = ("", "", "", "")
    _painted_tone: QBrush | None = None
    _fitted_layout: tuple[str, str, str, str] | None = None
    _disclosure_state: int = 0
    _sort_pill_text: str = ""
    _sort_pill_width: int = 0
    row_tones: ClassVar[tuple[type[ThemeColour], type[ThemeColour]]] = (
        SidebarToneColour,
        AlternateRowToneColour,
    )

    def draw(self, badge: str, label: str, summary: str, tooltip: str) -> None:
        """Draw this line's text; a line whose text is unchanged is left alone."""
        text = (badge, label, summary, tooltip)
        if text == self.drawn:
            return
        self.drawn = text
        self.setToolTip(0, tooltip)
        self.fit()

    def first_line(self) -> tuple[str, str]:
        """The status prefix and the name the line's first row draws."""
        badge, label, _, _ = self.drawn
        return self.status_prefix(badge), label

    def fit(self) -> bool:
        """Lay the text out for the width the tree gives this line: the name and the summary
        each end in an ellipsis where they would overflow, as Textual's rows elide, rather than
        being cut at the edge. The prefix (status, unread) always shows. Elision is the font's
        own ElideRight, the rule `ElidedLine` draws with."""
        prefix, name = self.first_line()
        summary = self.drawn[2]
        tree = self.treeWidget()
        if tree is not None:
            width = tree.line_width(self)
            metrics = tree.fontMetrics()
            right = Qt.TextElideMode.ElideRight
            name = metrics.elidedText(name, right, max(1, width - metrics.horizontalAdvance(prefix)))
            summary = metrics.elidedText(summary, right,
                                         max(1, width - metrics.horizontalAdvance(self.detail_text(""))))
        fitted = (name, prefix, summary, "")
        if fitted == self._fitted_layout:
            return False
        self._fitted_layout = fitted
        self.setData(0, LAYOUT_ROLE, StyledTextLayout(
            name=Segment(name), status_prefix=prefix, detail_line=summary, multiline=True))
        return True

    def placed(self) -> None:
        """A new line fits its text to the tree it just joined."""
        self.fit()

    def copy_relationship_into(self, target) -> None:
        """Override on relationship rows to transfer relationship metadata onto ``target``."""

    def take(self, line: SidebarItem) -> None:
        """A redraw's fresh ``line`` for this kept one: draw its text here."""
        self.draw(*line.drawn)

    def retired(self) -> None:
        """The line leaves the tree; a line running nothing has nothing to stop."""

    def sort_tooltip_text(self) -> str:
        """Tooltip for this line's trailing sort pill, or empty when it has none."""
        return ""

    def open_sort_menu(self, anchor: QPoint) -> None:
        """Open this line's trailing sort menu at ``anchor`` when it owns one."""

    def toggle_disclosure(self) -> None:
        """Toggle this item's expanded state when its disclosure button is pressed."""
        self.setExpanded(not self.isExpanded())

    def expansion_changed(self, expanded: bool) -> None:
        """Record a user's expand/collapse choice when this line persists its tree state."""

    def wave_span(self) -> tuple[int, int] | None:
        """The title characters the name wave covers now; None for a line that is not
        waving (`ConversationRow` waves while its thread works)."""
        return None

    def wave_running(self) -> bool:
        """Whether the line's name waves now: only a conversation's line ever does
        (`ConversationRow`, whose wave answers this before the line does)."""
        return False

    def subtree(self) -> Iterator[SidebarItem]:
        """This line and every line under it."""
        yield self
        for index in range(self.childCount()):
            yield from self.child(index).subtree()

    def visible_subtree(self) -> Iterator[SidebarItem]:
        """This line and every line currently reachable through expanded groups."""
        yield self
        if self.isExpanded():
            for index in range(self.childCount()):
                yield from self.child(index).visible_subtree()

    def activate(self, window: ClientApplication) -> None:
        """A group line opens and closes its group."""
        self.setExpanded(not self.isExpanded())

    def activate_in_switcher(self, switcher, window: ClientApplication) -> None:
        """Activation inside `QtBusSwitcher`: section headers expand/collapse without closing."""
        self.activate(window)

    async def menu_entries_in(self, listing: BusListing) -> tuple[MenuEntry, ...]:
        """What `HeldRowMenu` offers for this line: nothing, for most lines."""
        return ()

    def update_status_in(self, root: QTreeWidgetItem, text: SidebarStatusText) -> bool:
        """If this item is the sidebar's status row, update or remove it and return True."""
        return False

    def register_group_member(self, rows: dict[str, ConversationRow]) -> None:
        """Index this child row into its channel group's lookup when it is a conversation row."""

    def rebind_group_into(
        self,
        sidebar: Sidebar,
        channel_models: Mapping[str, ChannelRowModel],
        previous: dict[str, QtChannelGroup],
        rebuilt: dict[str, QtChannelGroup],
    ) -> None:
        """Rebind this top-level row's channel group into `rebuilt` when it is a channel row."""

    narrows_members = False
    """Whether the line shows members a search under its tree narrows now."""

    def channel_selection(self) -> ChannelSelection:
        """The channel a line listed under this one is read in: none, for most lines."""
        return NoChannel()


class GroupItem(MemberGroupLine, SidebarItem):
    """The shared `MemberGroupLine` on a tree item: its members are the item's children."""

    @property
    def members_open(self) -> bool:
        return self.isExpanded()

    def show_members(self, shown: bool) -> None:
        self.setExpanded(shown)

    def activate(self, window: ClientApplication) -> None:
        self.toggle_members()

    def toggle_disclosure(self) -> None:
        self.toggle_members()


class SidebarSection(GroupItem):
    """A group of rows with a title, such as Threads (Textual's `SidebarGroup`)."""

    def __init__(self, title: str) -> None:
        super().__init__()
        self.key = title
        self.draw("", title, "", "")


class OpensExpandedItem(SidebarItem):
    """A sidebar item whose shared model owns whether it starts expanded (`opens_expanded`)."""

    def placed(self) -> None:
        super().placed()
        tree = self.treeWidget()
        if tree is None:
            self.setExpanded(self.opens_expanded())
            return
        with tree.restoring_expansion():
            self.setExpanded(self.opens_expanded())


class OpenSection(WelcomeSectionLine, SidebarSection, OpensExpandedItem):
    """A titled section of rows that are not the sidebar model's (the buses, in the sidebar
    while it holds the window and in the bus switcher): open as the shared sidebar state says
    (`WelcomeSectionLine`), so it stays as the reader left it however often it is drawn
    again."""

    @property
    def section_title(self) -> str:
        return self.key

    @property
    def sidebar_state(self):
        return self.treeWidget().window.sidebar_state

    def expansion_changed(self, expanded: bool) -> None:
        self.sidebar_state.set_welcome_section_open(self.section_title, expanded)


class StatusSection(SidebarStatusLine, SidebarSection):
    """The status line at the top of the sidebar (the shared `SidebarStatusLine`, Textual's
    `SidebarStatus`): an observation status (`Connecting…`, `Behind`) or why the bus could
    not be read, its first line the title and the rest under it. Its fixed key keeps it
    across sibling-row updates."""

    def __init__(self, text: str) -> None:
        title, detail = self.status_rows(text)
        super().__init__(title)
        self.key = SidebarStatusLine.key
        self.draw("", title, detail, text)

    def update_status_in(self, root: QTreeWidgetItem, text: SidebarStatusText) -> bool:
        text.apply_to_status_section(root, self)
        return True


class WavingItem(QtClockedWave, SidebarItem):
    """A line whose name waves on the app's clock while what it names works (`NameWave`); the
    line is the animation's target."""

    busy = False
    """Whether what the line names works now."""
    _tree: ConversationRows | None = None

    def placed(self) -> None:
        super().placed()
        self._tree = self.treeWidget()
        self.follow_activity(self.busy)

    def take(self, line: SidebarItem) -> None:
        super().take(line)
        self.busy = line.busy
        self.follow_activity(self.busy)

    def retired(self) -> None:
        self._tree = None
        self.stop_wave()

    def wave_clock(self):
        return self.treeWidget().window.animation_clock

    def wave_visible(self) -> bool:
        tree = self._tree
        if tree is None:
            tree = self.treeWidget()
            if tree is None:
                return False
            self._tree = tree
        return tree._shown_on_screen and self in tree._visible_row_set()

    def repaint_wave(self) -> None:
        tree = self.treeWidget()
        if tree is not None:
            rect = tree.visualItemRect(self)
            if not rect.isEmpty():
                tree.viewport().update(rect)

    def wave_cells(self) -> tuple[int, int] | None:
        """The band's cells over the line's width in cells, as Textual's row paints it."""
        tree = self.treeWidget()
        if tree is None:
            return None
        return self.band_cells(self.wave_frame(), tree.line_width(self) // tree.char_width())


class ConversationRow(WavingItem, TargetLine, OpensExpandedItem):
    """A row that opens its target through the target's own polymorphic `open(context)`.

    `target` is a `NavigationTarget` (not specifically a `HistoryRouted`) because threads
    open via `KnownThreadTarget` → `thread_navigation.open` → `MailboxTab` → agent-bound
    view, while channels open via `channel_target()` → `session_navigation.history` →
    `CommsTab` → wire view. One row class, two destinations; the target picks.
    """

    def __init__(self, target: NavigationTarget) -> None:
        super().__init__()
        self.key = target.name
        self.target = target

    def activate(self, window: ClientApplication) -> None:
        window.open_row(self)

    @property
    def menu_tree(self) -> ConversationRows:
        return self.treeWidget()

    async def menu_entries_in(self, listing: BusListing) -> tuple[MenuEntry, ...]:
        return await self.menu_entries()

    def register_group_member(self, rows: dict[str, ConversationRow]) -> None:
        rows[self.key] = self

    def rebind_group_into(
        self,
        sidebar: Sidebar,
        channel_models: Mapping[str, ChannelRowModel],
        previous: dict[str, QtChannelGroup],
        rebuilt: dict[str, QtChannelGroup],
    ) -> None:
        name = self.key
        if name not in channel_models:
            return
        group = previous.get(name)
        if group is None or group.row is not self:
            group = QtChannelGroup(sidebar, name, self)
        else:
            group.rows = {}
        group.channel = channel_models[name]
        for child_index in range(self.childCount()):
            self.child(child_index).register_group_member(group.rows)
        rebuilt[name] = group

    def listed_channel(self) -> ChannelSelection:
        """The channel this line is listed under, as Textual's sidebar selection names it."""
        parent = self.parent()
        return parent.channel_selection() if parent is not None else NoChannel()


class ThreadLine(ThreadRowFace, ConversationRow):
    """A thread's line: the shared thread line text (`ThreadRowFace`) in the tree's two
    rows. It opens as a `KnownThreadTarget`, carrying the birth, as Textual's ThreadRow does."""

    @classmethod
    def of(cls, name: str, thread, *, pinned: bool, action_status: str | None,
           counts: type[UnreadCount]) -> ThreadLine:
        line = cls(KnownThreadTarget(name, thread.incarnation))
        line.present_thread(thread, pinned=pinned, action_status=action_status, counts=counts)
        return line

    def present_thread(self, row, *, pinned: bool, action_status: str | None, counts) -> None:
        self.busy = self.thread_busy(row, ThreadActionStatus.from_optional(action_status))
        super().present_thread(row, pinned=pinned, action_status=action_status, counts=counts)
        if self.treeWidget() is not None:
            self.follow_activity(self.busy)

    def show_thread_text(self, text: ThreadLineText) -> None:
        self.draw(text.badge, text.pin + text.name, text.detail, text.tooltip)


class ChannelEntry(ChannelRowFace, ConversationRow):
    """A channel's line: the shared channel line text (`ChannelRowFace`)."""

    def channel_selection(self) -> ChannelSelection:
        return OneChannel(self.target_name)

    @classmethod
    def of(cls, name: str, channel, *, counts: type[UnreadCount]) -> ChannelEntry:
        line = cls(channel_target(name))
        line.present_channel(channel, counts=counts)
        return line

    def show_channel_text(self, text: ChannelLineText) -> None:
        self.draw(text.badge, text.label, text.summary, text.tooltip)


class ChannelLine(HeaderLine, ChannelEntry):
    """A channel line in the Channels sidebar: its first row elides the name before the
    always-visible unread badge and trailing member-order pill, painted directly by
    `QtNameWaveDelegate` with zero child `QWidget`s in the tree viewport."""

    sort_choice: QtChannelSortControl | None = None
    order: type[ThreadSort]

    @classmethod
    def of(cls, name: str, channel: ChannelRowModel, *, counts: type[UnreadCount]) -> ChannelLine:
        line = super().of(name, channel, counts=counts)
        line.order = channel.order
        return line

    def _on_sort_changed(self) -> None:
        tree = self.treeWidget()
        if tree is None:
            return
        self.fit()
        rect = tree.visualItemRect(self)
        if not rect.isEmpty():
            tree.viewport().update(rect)

    def _sort_menu_anchor(self) -> QPoint:
        tree = self.treeWidget()
        if tree is None:
            return QPoint()
        item_rect = tree.visualItemRect(self)
        pill = tree.sort_pill_rect(self, item_rect)
        if not pill.isEmpty():
            return tree.viewport().mapToGlobal(pill.bottomLeft())
        return QtMenu.anchor_of(tree)

    def placed(self) -> None:
        tree = self.treeWidget()
        self.sort_choice = QtChannelSortControl(
            tree.window,
            self.target_name,
            tree,
            on_changed=self._on_sort_changed,
            anchor_provider=self._sort_menu_anchor,
        )
        self.sort_choice.update_order(self.order)
        super().placed()

    def take(self, line: ChannelLine) -> None:
        super().take(line)
        self.order = line.order
        if self.sort_choice is not None:
            self.sort_choice.update_order(line.order)

    def sort_tooltip_text(self) -> str:
        return self.sort_choice.sort_tooltip if self.sort_choice is not None else ""

    def open_sort_menu(self, anchor: QPoint) -> None:
        if self.sort_choice is not None:
            self.sort_choice.open_choices(anchor)

    def fit(self) -> bool:
        """Elide the channel title so its unread badge always shows and, when wide enough
        for at least 8 title chars, reserve room on the right for the painted sort pill."""
        badge, label, summary, _ = self.drawn
        badge_text = self.badge_stretch(badge)
        sort_label = self.sort_choice.sort_label if self.sort_choice is not None else ""
        tree = self.treeWidget()
        if tree is not None:
            width = tree.line_width(self)
            metrics = tree.fontMetrics()
            right = Qt.TextElideMode.ElideRight
            badge_w = metrics.horizontalAdvance(badge_text) if badge else 0
            sort_w = (metrics.horizontalAdvance(sort_label) + 8) if sort_label else 0
            min_title = metrics.averageCharWidth() * 8
            show_sort = bool(sort_label) and width >= min_title + badge_w + UiGap.tight + sort_w
            self._sort_pill_text = sort_label if show_sort else ""
            self._sort_pill_width = (sort_w - 8) if show_sort else 0
            reserved = badge_w + (UiGap.tight + sort_w if show_sort else 0)
            name = metrics.elidedText(label, right, max(1, width - reserved)) + badge_text
            summary = metrics.elidedText(
                summary, right, max(1, width - metrics.horizontalAdvance(self.detail_text("")))
            )
        else:
            self._sort_pill_text = ""
            self._sort_pill_width = 0
            name = label + badge_text
        fitted = (name, "", summary, self._sort_pill_text)
        if fitted == self._fitted_layout:
            return False
        self._fitted_layout = fitted
        self.setData(
            0,
            LAYOUT_ROLE,
            StyledTextLayout(name=Segment(name), status_prefix="", detail_line=summary, multiline=True),
        )
        return True

    def opens_expanded(self) -> bool:
        default = super().opens_expanded()
        tree = self.treeWidget()
        return default if tree is None else tree.window.sidebar_state.is_expanded(self.target_name, default)

    def expansion_changed(self, expanded: bool) -> None:
        tree = self.treeWidget()
        if tree is not None:
            tree.window.sidebar_state.set_expanded(self.target_name, expanded)

    @property
    def narrows_members(self) -> bool:
        return self.isExpanded()

    def wave_cells(self) -> tuple[int, int] | None:
        """Channel headers do not run a name wave."""
        return None


class SelectedChannelLine(StripHeadLine, GroupItem, ChannelLine):
    """The selected channel's row, heading the bar under its composer."""

    def expansion_changed(self, expanded: bool) -> None:
        return None


class NewSessionRow(NewSessionControl, SidebarItem):
    """The Channels sidebar's first line, as Textual's `NewSessionButton`: a tap starts what
    the shared `NewSessionControl` says (this launch's session while no tab is shown, a thread
    in the selected project beside one)."""

    key = NewSessionControl.label

    def __init__(self) -> None:
        super().__init__()
        self.draw("", self.label, "", "Start a thread in the selected project")

    def activate(self, window: ClientApplication) -> None:
        window.run_operation(MenuActionRun, partial(self.start_session, window))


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


class HeldRowMenu(QObject):
    """A tree line's menu (SidebarItem.menu_entries), offered where a mouse right-clicks it
    or a finger is held on it (`FingerPress` delivers a held finger as the same context-menu
    request), in the window's own panel, as its menu is (QtToadApp.offer). Every tree of
    conversation rows has one, as every Textual sidebar row answers a right-click
    (`CommsRow.context_activation`). ``listing`` is what a row's entries act through: its
    ``host`` window, and for a bus row the listing that can forget it (`BusListing`)."""

    def __init__(self, rows: ConversationRows, listing) -> None:
        super().__init__(rows)
        self.rows, self.listing = rows, listing
        rows.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        rows.customContextMenuRequested.connect(self.offer)

    def offer(self, point: QPoint) -> None:
        """``point`` is in the tree's viewport, where QAbstractScrollArea reports it. The
        line's own menu (`SidebarItem.menu_entries_in`: a target line's declared
        `TargetLine.menu_entries`, a bus line's shared actions) is read, then offered."""
        rows = self.rows
        item: SidebarItem | None = rows.itemAt(point)
        if item is None:
            return
        # In the host window's coordinates, where `offer_entries` places its anchor
        # (`ConversationRows.window` names the app, hiding QWidget.window()).
        pressed = rows.viewport().mapTo(self.listing.host, point)
        asyncio.ensure_future(self.offer_read(item, QRect(pressed, QSize(1, 1))))

    async def offer_read(self, item: SidebarItem, anchor: QRect) -> None:
        """A target line's commands are read off the UI thread, then offered at the press."""
        entries = await item.menu_entries_in(self.listing)
        if entries:
            self.listing.host.offer_entries(entries, anchor)


class TreeItemRows[KeyT](KeyedRows[KeyT]):
    """The shared `KeyedRows` reconciliation over one tree item's children. Qt forgets an
    item's open groups when the item is taken out of the tree, so a reorder reopens them
    where they land."""

    parent: QTreeWidgetItem

    def member_order(self) -> Iterator[QTreeWidgetItem]:
        return (self.parent.child(index) for index in range(self.parent.childCount()))

    def row_attached(self, row: QTreeWidgetItem) -> bool:
        return row.parent() is self.parent or (row.parent() is None and row.treeWidget() is not None
                                               and self.parent is row.treeWidget().invisibleRootItem())

    def mount_rows(self, rows: Iterable[QTreeWidgetItem]) -> None:
        """Register the selected native children, then publish each line's placement."""
        rows = tuple(rows)
        self.parent.addChildren(rows)
        for row in rows:
            row.placed()

    def reconcile_keys(self, wanted: Iterable[KeyT], *, changed: frozenset[KeyT] = frozenset()) -> None:
        tree = self.parent.treeWidget()
        if tree is None:
            super().reconcile_keys(wanted, changed=changed)
            return
        with tree.batching_row_tones():
            super().reconcile_keys(wanted, changed=changed)

    def order_rows(self, position) -> None:
        """Move only the lines out of place, each where it belongs, reopening its groups."""
        tree = self.parent.treeWidget()
        if tree is None:
            self._order_rows_immediate(position)
            return
        with tree.batching_row_tones(), tree.restoring_expansion():
            self._order_rows_immediate(position)

    def _order_rows_immediate(self, position) -> None:
        ordered = sorted(self.member_order(), key=position)
        out_of_place = sum(1 for index, row in enumerate(ordered) if self.parent.child(index) is not row)
        if not out_of_place:
            return
        # Replace children in one bulk takeChildren/addChildren pair (2 signals) instead of N
        # individual takeChild/insertChild pairs (2N signals that each clear the delegate cache).
        if out_of_place > 1:
            states = [(group, group.isExpanded(), group.isSelected()) for row in ordered for group in row.subtree()]
            self.parent.takeChildren()
            self.parent.addChildren(ordered)
            for group, opened, selected in states:
                group.setExpanded(opened)
                group.setSelected(selected)
            return
        for index, row in enumerate(ordered):
            if self.parent.child(index) is not row:
                states = [(group, group.isExpanded(), group.isSelected()) for group in row.subtree()]
                self.parent.takeChild(self.parent.indexOfChild(row))
                self.parent.insertChild(index, row)
                for group, opened, selected in states:
                    group.setExpanded(opened)
                    group.setSelected(selected)

    def retire_row(self, row: QTreeWidgetItem) -> None:
        for line in row.subtree():
            line.retired()
        self.parent.removeChild(row)


class KeptLines(TreeItemRows[tuple[type, str]]):
    """One tree line's children through one redraw, by kind and key, on the shared
    `KeyedRows`: a line still wanted keeps its item, so a press on it and its open or closed
    group survive the update; a new line joins; the lines no longer wanted go and the rest
    take the drawn order when the redraw closes."""

    def __init__(self, parent: QTreeWidgetItem) -> None:
        self.parent = parent
        self.rows = {(type(line), line.key): line for line in self.member_order()}
        self.wanted: list[tuple[type, str]] = []

    def keep[Row: SidebarItem](self, line: Row) -> Row:
        key = (type(line), line.key)
        kept = self.rows.get(key)
        if kept is None:
            # A new line joins where this redraw has reached, so a steady listing moves nothing.
            kept = self.rows[key] = line
            self.parent.insertChild(len(self.wanted), line)
            line.placed()
        else:
            kept.take(line)
        self.wanted.append(key)
        return kept

    def create_row(self, key):
        raise LookupError(f"{key} was drawn without being kept")

    def group(self, line: SidebarItem) -> KeptLines:
        """``line`` kept, with its own children kept in turn until the group closes."""
        return KeptLines(self.keep(line))

    def close(self) -> None:
        self.reconcile_keys(self.wanted, changed=frozenset())

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *raised: object) -> None:
        self.close()


class QtDisclosureDelegate(TreeDisclosure, QStyledItemDelegate, metaclass=PyQtWidgetMeta):
    """Paints the shared expand/collapse button on the left of expandable rows and offsets
    their text past the button, so `QtDisclosureTree` disables `rootIsDecorated` and keeps
    child rows from indenting further in than their parent's collapse button."""

    def __init__(self, tree: QtDisclosureTree) -> None:
        super().__init__(tree)
        self._tree = tree

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        item = self._tree.itemFromIndex(index)
        if item is None or not self._tree.item_has_disclosure(item):
            super().paint(painter, option, index)
            return
        gutter = self._tree.disclosure_gutter()
        opt = QStyleOptionViewItem(option)
        opt.rect = QRect(
            option.rect.left() + gutter,
            option.rect.top(),
            max(1, option.rect.width() - gutter),
            option.rect.height(),
        )
        super().paint(painter, opt, index)
        self._tree.paint_disclosure_button(
            painter,
            self._tree.disclosure_button_rect(option.rect),
            expanded=item.isExpanded(),
            hovered=self._tree.is_disclosure_hovered(index),
        )

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        size = super().sizeHint(option, index)
        item = self._tree.itemFromIndex(index)
        min_h = max(self._tree.fontMetrics().height() + 8, 24)
        extra = self._tree.disclosure_gutter() if item is not None and self._tree.item_has_disclosure(item) else 0
        return QSize(size.width() + extra, max(size.height(), min_h))


class QtDisclosureTree(RowTree, QTreeWidget, metaclass=PyQtWidgetMeta):
    """Shared Qt tree owner of the `TreeDisclosure` / `RowTree` layout:
    - disables Qt's `rootIsDecorated` double-indent so child rows indent by `member_indent`
      (<= `disclosure_cells`), never further in than their parent's collapse button;
    - paints a larger, distinctly toned expand/collapse button on expandable rows;
    - toggles expansion on a press-release inside that button without activating the row."""

    _cached_char_width: tuple[QFont, int] | None = None
    _cached_disclosure_gutter: int = 0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setExpandsOnDoubleClick(False)
        self.setIndentation(self.member_indent * self.char_width())
        self._cached_disclosure_gutter = self.disclosure_button_width() + UiGap.tight
        self._disclosure_surface = QColor("#475020")
        self._disclosure_hover = QColor("#5c6825")
        self._disclosure_ink = QColor("#c3c3c3")
        self._pressed_disclosure = QPersistentModelIndex()
        self._hovered_disclosure = QPersistentModelIndex()
        self._disclosure_active_item: QTreeWidgetItem | None = None
        self._hover_tracks_disclosure = toad_platform.host.input_modality.hover_highlights
        if self._hover_tracks_disclosure:
            self.setMouseTracking(True)
        self.setItemDelegateForColumn(0, QtDisclosureDelegate(self))

    def char_width(self) -> int:
        font = self.font()
        cached = self._cached_char_width
        if cached is not None and cached[0] == font:
            return cached[1]
        width = max(1, self.fontMetrics().averageCharWidth())
        self._cached_char_width = (QFont(font), width)
        return width

    def disclosure_button_width(self) -> int:
        cell = self.char_width()
        return max(self.disclosure_cells * cell, self.fontMetrics().height() + 4)

    def disclosure_gutter(self) -> int:
        if self._cached_disclosure_gutter > 0 and self._cached_char_width is not None and self._cached_char_width[0] == self.font():
            return self._cached_disclosure_gutter
        gutter = self.disclosure_button_width() + UiGap.tight
        self._cached_disclosure_gutter = gutter
        return gutter

    def disclosure_button_rect(self, item_rect: QRect) -> QRect:
        width = self.disclosure_button_width() - 2
        height = max(14, item_rect.height() - 4)
        return QRect(item_rect.left() + 1, item_rect.top() + 2, width, height)

    def item_has_disclosure(self, item: QTreeWidgetItem) -> bool:
        return (
            item.childCount() > 0
            or item.childIndicatorPolicy() == QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
        )

    def is_disclosure_hovered(self, index) -> bool:
        return (
            (self._hovered_disclosure.isValid() and self._hovered_disclosure == index)
            or (self._pressed_disclosure.isValid() and self._pressed_disclosure == index)
        )

    def sync_disclosure_colours(self, renderer: QtLineRenderer) -> None:
        self._disclosure_surface = QColor(renderer.theme(self.disclosure_surface_tone))
        self._disclosure_hover = QColor(renderer.theme(self.disclosure_hover_tone))
        self._disclosure_ink = QColor(renderer.theme(self.disclosure_ink_colour))
        self._cached_char_width = None
        self._cached_disclosure_gutter = 0
        self.setIndentation(self.member_indent * self.char_width())
        self._cached_disclosure_gutter = self.disclosure_button_width() + UiGap.tight
        self.viewport().update()

    def paint_disclosure_button(
        self,
        painter: QPainter,
        button_rect: QRect,
        *,
        expanded: bool,
        hovered: bool = False,
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._disclosure_hover if hovered else self._disclosure_surface)
        painter.drawRoundedRect(button_rect, 3.0, 3.0)
        cx = button_rect.left() + button_rect.width() / 2.0
        cy = button_rect.top() + button_rect.height() / 2.0
        size = max(4.5, min(button_rect.width(), button_rect.height()) * 0.27)
        if expanded:
            triangle = QPolygonF([
                QPointF(cx - size, cy - size * 0.6),
                QPointF(cx + size, cy - size * 0.6),
                QPointF(cx, cy + size * 0.8),
            ])
        else:
            triangle = QPolygonF([
                QPointF(cx - size * 0.6, cy - size),
                QPointF(cx + size * 0.8, cy),
                QPointF(cx - size * 0.6, cy + size),
            ])
        painter.setBrush(self._disclosure_ink)
        painter.drawPolygon(triangle)
        painter.restore()

    def _disclosure_index_at(self, pos: QPoint):
        index = self.indexAt(pos)
        if not index.isValid():
            return None
        item = self.itemFromIndex(index)
        if item is None or not self.item_has_disclosure(item):
            return None
        rect = self.visualRect(index)
        if rect.left() <= pos.x() < rect.left() + self.disclosure_gutter():
            return index
        return None

    def _sync_active_disclosure_item(self) -> None:
        if self._pressed_disclosure.isValid():
            self._disclosure_active_item = self.itemFromIndex(self._pressed_disclosure)
        elif self._hovered_disclosure.isValid():
            self._disclosure_active_item = self.itemFromIndex(self._hovered_disclosure)
        else:
            self._disclosure_active_item = None

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._disclosure_index_at(event.position().toPoint())
            if hit is not None:
                self._pressed_disclosure = QPersistentModelIndex(hit)
                self._sync_active_disclosure_item()
                self.viewport().update(self.visualRect(hit))
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._pressed_disclosure.isValid():
            pressed = self._pressed_disclosure
            self._pressed_disclosure = QPersistentModelIndex()
            self._sync_active_disclosure_item()
            item = self.itemFromIndex(pressed)
            hit = self._disclosure_index_at(event.position().toPoint())
            if item is not None:
                if hit is not None and hit == pressed:
                    item.toggle_disclosure()
                self.viewport().update(self.visualRect(pressed))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._disclosure_index_at(event.position().toPoint())
            if hit is not None:
                item = self.itemFromIndex(hit)
                if item is not None:
                    item.toggle_disclosure()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._hover_tracks_disclosure:
            hit = self._disclosure_index_at(event.position().toPoint())
            next_hover = QPersistentModelIndex(hit) if hit is not None else QPersistentModelIndex()
            if next_hover != self._hovered_disclosure:
                previous = self._hovered_disclosure
                self._hovered_disclosure = next_hover
                self._sync_active_disclosure_item()
                if previous.isValid():
                    self.viewport().update(self.visualRect(previous))
                if next_hover.isValid():
                    self.viewport().update(self.visualRect(next_hover))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._hovered_disclosure.isValid():
            previous = self._hovered_disclosure
            self._hovered_disclosure = QPersistentModelIndex()
            self._sync_active_disclosure_item()
            self.viewport().update(self.visualRect(previous))
        super().leaveEvent(event)


class ConversationRows(LineMenuTree, QtDisclosureTree, QtHintTargetSource):
    """A tree of Toad's conversation rows in the theme's sidebar tones, every other row a
    step off: pyqt-reactive's preview delegate paints each row's unread badge and label with
    its summary under it in muted text; a tap activates the line."""

    def _visible_row_items(self) -> list[tuple[QTreeWidgetItem, QRect]]:
        if not self.isVisible() or not self.isEnabled():
            return []
        vp = self.viewport()
        vp_rect = vp.rect()
        visible: list[tuple[QTreeWidgetItem, QRect]] = []
        item = self.itemAt(0, 0)
        while item is not None:
            rect = self.visualItemRect(item)
            if rect.top() > vp_rect.bottom():
                break
            if not rect.isEmpty() and rect.intersects(vp_rect):
                visible.append((item, rect))
            item = self.itemBelow(item)
        return visible

    def primary_hint_targets(self, host):
        vp = self.viewport()
        targets = []
        for item, rect in self._visible_row_items():
            x, y = self.hint_anchor(vp, host, QPoint(rect.left() + 4, rect.top() + 2))
            targets.append(QtCallbackHintTarget(vp, x, y, lambda it=item: self.activate(it)))
            if item._sort_pill_text:
                pill = self.sort_pill_rect(item, rect)
                if not pill.isEmpty():
                    sx, sy = self.hint_anchor(vp, host, pill.topLeft())
                    anchor = vp.mapToGlobal(pill.bottomLeft())
                    targets.append(QtCallbackHintTarget(vp, sx, sy, lambda it=item, pt=anchor: it.open_sort_menu(pt)))
        return targets

    def context_hint_targets(self, host):
        vp = self.viewport()
        targets = []
        for _item, rect in self._visible_row_items():
            x, y = self.hint_anchor(vp, host, QPoint(rect.left() + 4, rect.top() + 2))
            center = rect.center()
            targets.append(
                QtCallbackHintTarget(vp, x, y, lambda pt=center: self.customContextMenuRequested.emit(pt))
            )
        return targets

    def __init__(self, window: ClientApplication, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.window = window
        # One column: a line's text spans the row, as Textual's rows do. Channel lines paint
        # their trailing sort pill directly in `QtNameWaveDelegate` with zero child widgets.
        self.setColumnCount(1)
        self._sort_ink = QColor(148, 163, 184)
        self._sort_hover_ink = QColor(241, 245, 249)
        self._sort_hover_bg = QColor(51, 65, 85, 160)
        self._hovered_sort = QPersistentModelIndex()
        self._pressed_sort = QPersistentModelIndex()
        self._sort_active_item: QTreeWidgetItem | None = None
        self._shown_on_screen = False
        self._visible_rows_cache: set[QTreeWidgetItem] | None = None
        window.renderer.themed(self, self.paint_colours)
        self.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        # Row backgrounds come polymorphically from each item's shared `row_tones`
        # (`ChannelRowFace.row_tones` for channels, `ThreadRowFace.row_tones` for threads)
        # prepared onto `BackgroundRole` when rows or themes change so Qt C++ paints them
        # with zero per-frame Python work.
        self.setAlternatingRowColors(False)
        self.setVerticalScrollMode(QTreeWidget.ScrollMode.ScrollPerPixel)
        # Tap activates (`itemClicked`) and long-press opens `HeldRowMenu`; nothing reads
        # Qt's selection model, and default `SingleSelection` left tapped/dragged channel
        # and thread rows stuck highlighted green until another row was tapped.
        self.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tone_batch_depth = 0
        self._restoring_expansion = 0
        self._dirty_tone_parents: dict[int, tuple[QTreeWidgetItem, int]] = {}
        self._paint_vp_width = 0
        self._paint_dpr = 0.0
        self._paint_active = True
        self._paint_can_select = False
        self._paint_can_focus = False
        self.itemClicked.connect(self.activate)
        self.itemExpanded.connect(self._on_item_expanded)
        self.itemCollapsed.connect(self._on_item_collapsed)
        self.model().rowsInserted.connect(self._paint_row_tones_from)
        self.model().rowsRemoved.connect(self._paint_row_tones_from)

    def row_menu_context(self, line: ConversationRow):
        """Textual's context for the same line (`NavigationTarget.menu_context`): the open tab
        showing its target, and the channel it is listed under."""
        sidebar = self.window.sidebar
        return line.target.menu_context(sidebar, mode_name=sidebar.find_open_views().get(line.target_name),
                                        channel=line.listed_channel())

    @property
    def host(self) -> ClientApplication:
        """The window a row's menu entries act in (`HeldRowMenu`)."""
        return self.window

    def copy_name(self, name: str) -> None:
        self.window.copy_to_clipboard(name)

    def paint_colours(self) -> None:
        """The tree's stylesheet, prepared row-tone brushes, and line delegate colours under
        the current scheme. Omitting a base `QTreeWidget::item` background rule lets Qt's
        C++ style paint each item's `BackgroundRole` brush directly with zero per-frame
        Python calls."""
        window = self.window
        scheme = window.theme.color_scheme
        renderer = window.renderer
        bar = self.scrollbar_cells * self.fontMetrics().averageCharWidth()
        sidebar_bg = renderer.theme(SidebarToneColour)
        ink_hex = renderer.theme(WorkspaceTabTones.active_text_colour)
        hover_bg = scheme.to_hex(scheme.hover_bg)
        selection_bg = scheme.to_hex(scheme.selection_bg)
        selection_ink = scheme.to_hex(scheme.selection_text)
        modality = toad_platform.host.input_modality
        QtLineRenderer.apply_sheet(
            self,
            f"QTreeWidget {{ background-color: {sidebar_bg}; color: {ink_hex};"
            f" border: none; border-radius: 3px; selection-background-color: {selection_bg}; }}"
            + modality.hover_rule(f"QTreeWidget::item:hover {{ background-color: {hover_bg}; }}")
            + f"QTreeWidget::item:selected {{ background-color: {selection_bg}; color: {selection_ink}; }}"
            + _scrollbar_qss(renderer, fixed_thickness=False)
            + f"QScrollBar:vertical {{ width: {bar}px; }}"
            f"QScrollBar:horizontal {{ height: {bar}px; }}",
        )
        self._tone_brushes: dict[type[ThemeColour], QBrush] = {}
        self._sort_ink = QColor(renderer.theme(MutedRole.colour))
        self._sort_hover_ink = QColor(ink_hex)
        self._sort_hover_bg = QColor(hover_bg)
        self.sync_disclosure_colours(renderer)
        self._paint_subtree_row_tones(self.invisibleRootItem())
        previous = self.itemDelegateForColumn(0)
        self.delegate = QtNameWaveDelegate(
            QColor(renderer.theme(WorkspaceTabTones.underline_colour)),
            scheme.to_qcolor(scheme.text_primary),
            scheme.to_qcolor(scheme.text_secondary),
            scheme.to_qcolor(scheme.selection_text),
            self,
        )
        self.setItemDelegateForColumn(0, self.delegate)
        if previous is not None:
            previous.deleteLater()

    def sort_pill_rect(self, item: SidebarItem, item_rect: QRect) -> QRect:
        """Right-aligned first-row bounding box for a channel row's painted sort pill."""
        if not item._sort_pill_text or item._sort_pill_width <= 0 or item_rect.isEmpty():
            return QRect()
        pad_x = 4
        width = item._sort_pill_width + pad_x * 2
        height = self.fontMetrics().lineSpacing()
        left = item_rect.right() - MultilinePreviewItemDelegate.TEXT_INSET_X - width + 1
        top = item_rect.top() + MultilinePreviewItemDelegate.TEXT_INSET_Y
        return QRect(left, top, width, height)

    def paint_sort_pill(
        self,
        painter: QPainter,
        pill_rect: QRect,
        text: str,
        *,
        hovered: bool = False,
    ) -> None:
        if pill_rect.isEmpty() or not text:
            return
        painter.save()
        if hovered:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._sort_hover_bg)
            painter.drawRoundedRect(pill_rect, 3.0, 3.0)
        painter.setFont(self.font())
        painter.setPen(self._sort_hover_ink if hovered else self._sort_ink)
        painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def _sort_index_at(self, pos: QPoint):
        index = self.indexAt(pos)
        if not index.isValid():
            return None
        item = self.itemFromIndex(index)
        if item is None or not item._sort_pill_text:
            return None
        if self.sort_pill_rect(item, self.visualRect(index)).contains(pos):
            return index
        return None

    def _sync_active_sort_item(self) -> None:
        if self._pressed_sort.isValid():
            self._sort_active_item = self.itemFromIndex(self._pressed_sort)
        elif self._hovered_sort.isValid():
            self._sort_active_item = self.itemFromIndex(self._hovered_sort)
        else:
            self._sort_active_item = None

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._sort_index_at(event.position().toPoint())
            if hit is not None:
                self._pressed_sort = QPersistentModelIndex(hit)
                self._sync_active_sort_item()
                self.viewport().update(self.visualRect(hit))
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._pressed_sort.isValid():
            pressed = self._pressed_sort
            self._pressed_sort = QPersistentModelIndex()
            self._sync_active_sort_item()
            item = self.itemFromIndex(pressed)
            hit = self._sort_index_at(event.position().toPoint())
            rect = self.visualRect(pressed)
            if item is not None:
                self.viewport().update(rect)
                if hit is not None and hit == pressed:
                    pill = self.sort_pill_rect(item, rect)
                    anchor = self.viewport().mapToGlobal(pill.bottomLeft() if not pill.isEmpty() else rect.bottomRight())
                    item.open_sort_menu(anchor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._sort_index_at(event.position().toPoint()) is not None:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._hover_tracks_disclosure:
            hit = self._sort_index_at(event.position().toPoint())
            next_hover = QPersistentModelIndex(hit) if hit is not None else QPersistentModelIndex()
            if next_hover != self._hovered_sort:
                previous = self._hovered_sort
                self._hovered_sort = next_hover
                self._sync_active_sort_item()
                if previous.isValid():
                    self.viewport().update(self.visualRect(previous))
                if next_hover.isValid():
                    self.viewport().update(self.visualRect(next_hover))
                    item = self.itemFromIndex(next_hover)
                    self.viewport().setToolTip(item.sort_tooltip_text() if item is not None else "")
                else:
                    self.viewport().setToolTip("")
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._hovered_sort.isValid():
            previous = self._hovered_sort
            self._hovered_sort = QPersistentModelIndex()
            self._sync_active_sort_item()
            self.viewport().setToolTip("")
            self.viewport().update(self.visualRect(previous))
        super().leaveEvent(event)

    def _visible_row_set(self) -> set[QTreeWidgetItem]:
        """Cached set of items intersecting the viewport; recomputed once per scroll, resize,
        or structural change in O(visible rows) instead of calling `visualItemRect` on every
        waving item at 120 Hz."""
        cached = self._visible_rows_cache
        if cached is not None:
            return cached
        visible: set[QTreeWidgetItem] = set()
        if self._shown_on_screen:
            vp_rect = self.viewport().rect()
            item = self.itemAt(0, 0)
            while item is not None:
                rect = self.visualItemRect(item)
                if rect.top() > vp_rect.bottom():
                    break
                if not rect.isEmpty() and rect.intersects(vp_rect):
                    visible.add(item)
                item = self.itemBelow(item)
        self._visible_rows_cache = visible
        return visible

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # type: ignore[override]
        self._visible_rows_cache = None
        super().scrollContentsBy(dx, dy)

    def doItemsLayout(self) -> None:  # type: ignore[override]
        self._visible_rows_cache = None
        super().doItemsLayout()

    def _row_tone_brush(self, tone: type[ThemeColour]) -> QBrush:
        brush = self._tone_brushes.get(tone)
        if brush is None:
            brush = self._tone_brushes[tone] = QBrush(QColor(self.window.renderer.theme(tone)))
        return brush

    @contextmanager
    def batching_row_tones(self) -> Iterator[None]:
        """Coalesce per-insert/remove row-tone repaints across a bulk tree update or reorder
        so painting N rows costs O(N) instead of O(N^2) and skips unchanged brushes."""
        self._tone_batch_depth += 1
        try:
            yield
        finally:
            self._tone_batch_depth -= 1
            if self._tone_batch_depth == 0:
                if self._dirty_tone_parents:
                    dirty = tuple(self._dirty_tone_parents.values())
                    self._dirty_tone_parents.clear()
                    for parent, start in dirty:
                        if shiboken6.isValid(parent) and parent.treeWidget() is self:
                            self._paint_children_tones(parent, start)
                    self._visible_rows_cache = None

    def _sync_item_disclosure(self, item: QTreeWidgetItem) -> None:
        if not isinstance(item, SidebarItem):
            return
        state = (2 if item.isExpanded() else 1) if item.childCount() > 0 else 0
        if item._disclosure_state != state:
            had_button = bool(item._disclosure_state)
            item._disclosure_state = state
            if had_button != bool(state):
                item.fit()
            rect = self.visualItemRect(item)
            if not rect.isEmpty():
                self.viewport().update(rect)

    def _paint_children_tones(self, parent: QTreeWidgetItem, start: int = 0) -> None:
        self._sync_item_disclosure(parent)
        for row in range(start, parent.childCount()):
            child = parent.child(row)
            self._sync_item_disclosure(child)
            brush = self._row_tone_brush(child.row_tones[row % 2])
            if child._painted_tone is not brush:
                child._painted_tone = brush
                child._painted_rgba = brush.color().rgba()
                child.setBackground(0, brush)

    def _paint_subtree_row_tones(self, parent: QTreeWidgetItem) -> None:
        self._paint_children_tones(parent)
        for row in range(parent.childCount()):
            child = parent.child(row)
            if child.childCount():
                self._paint_subtree_row_tones(child)

    def _paint_row_tones_from(self, parent_index, first: int, _last: int) -> None:
        self._visible_rows_cache = None
        parent = self.itemFromIndex(parent_index) if parent_index.isValid() else self.invisibleRootItem()
        if parent is None:
            return
        if self._tone_batch_depth > 0:
            key = id(parent)
            prev = self._dirty_tone_parents.get(key)
            if prev is None or first < prev[1]:
                self._dirty_tone_parents[key] = (parent, first)
            return
        self._paint_children_tones(parent, first)

    def drawBranches(self, painter: QPainter, rect: QRect, index) -> None:  # type: ignore[override]
        """Paint the left indentation gutter in the item's prepared shared row tone.
        Expand/collapse buttons are drawn inside expandable items' own left gutter so leaf
        children never pay an extra empty branch column."""
        item = self.itemFromIndex(index)
        if item is None:
            return
        brush = item._painted_tone
        if brush is not None:
            painter.fillRect(rect, brush)

    def activate(self, item: SidebarItem) -> None:
        item.activate(self.window)

    def line_width(self, item: SidebarItem) -> int:
        """The text width a line at ``item``'s depth gets: the viewport less its ancestors'
        indentation, any left disclosure button, and the delegate's text inset."""
        depth = int(self.rootIsDecorated())
        parent = item.parent()
        while parent is not None:
            depth += 1
            parent = parent.parent()
        button = self.disclosure_gutter() if item._disclosure_state else 0
        return (self.viewport().width() - self.indentation() * depth - button
                - 2 * MultilinePreviewItemDelegate.TEXT_INSET_X)

    def _fit_lines_batched(self, lines: Iterator[SidebarItem]) -> None:
        """Fit a batch of sidebar items without per-item `dataChanged` -> `updateEditorGeometries()`
        O(N^2) cascades, then relayout once if any line's elision changed."""
        model = self.model()
        was_blocked = model.blockSignals(True)
        changed = False
        try:
            with self.batching_row_tones():
                for line in lines:
                    if line.fit():
                        changed = True
        finally:
            model.blockSignals(was_blocked)
        if changed:
            self.delegate.forget_rows()
            self.doItemsLayout()
            self.viewport().update()

    @contextmanager
    def restoring_expansion(self) -> Iterator[None]:
        """Suppress saving tree expansion while placing or reordering rows programmatically."""
        self._restoring_expansion += 1
        try:
            yield
        finally:
            self._restoring_expansion -= 1

    def _on_item_expanded(self, item: SidebarItem) -> None:
        self._visible_rows_cache = None
        self._sync_item_disclosure(item)
        self._fit_expanded_children(item)
        if self._restoring_expansion == 0:
            item.expansion_changed(True)

    def _on_item_collapsed(self, item: SidebarItem) -> None:
        self._visible_rows_cache = None
        self._sync_item_disclosure(item)
        if self._restoring_expansion == 0:
            item.expansion_changed(False)

    def _fit_expanded_children(self, item: SidebarItem) -> None:
        """Fit children revealed when a collapsed group expands (skipped during resize)."""
        self._fit_lines_batched(
            line for index in range(item.childCount())
            for line in item.child(index).visible_subtree()
        )

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._shown_on_screen = True
        self._visible_rows_cache = None
        vp = self.viewport()
        self._paint_vp_width = vp.width()
        self._paint_dpr = vp.devicePixelRatioF()
        self._paint_active = self.isActiveWindow()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._shown_on_screen = False
        self._visible_rows_cache = None
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange:
            self._paint_active = self.isActiveWindow()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        """A new width fits every currently visible line's text again; collapsed groups fit
        lazily on expansion."""
        super().resizeEvent(event)
        self._visible_rows_cache = None
        vp = self.viewport()
        self._paint_vp_width = vp.width()
        self._paint_dpr = vp.devicePixelRatioF()
        width = event.size().width()
        if width <= 0 or width == event.oldSize().width():
            return
        root = self.invisibleRootItem()
        self._fit_lines_batched(
            line for index in range(root.childCount())
            for line in root.child(index).visible_subtree()
        )

    def items(self):
        return (self.topLevelItem(index) for index in range(self.topLevelItemCount()))

    def retire_all(self) -> None:
        """Every line stops what it runs before the tree is destroyed with its window: a line
        that waves holds its place on the animation clock, which asks each one whether it is
        visible, and a line deleted with its wave running answered "the C++ object is deleted"
        into the clock on the way out."""
        for item in self.items():
            for line in item.subtree():
                line.retired()

    def redraw(self, draw: Callable[[KeptLines], object]) -> None:
        """Draw every line again in place, by kind and key: a line still wanted keeps its
        item, so a finger on it still lands and a group keeps its open or closed state; a
        line no longer wanted goes. Rows change in place; nothing is cleared and rebuilt."""
        with self.batching_row_tones():
            with KeptLines(self.invisibleRootItem()) as top:
                draw(top)


class NoopNavigation(NavigationRefresh):
    """Qt does not yet maintain a shared navigation cursor across the sidebar tree."""

    def apply(self) -> None:
        return


class QtChannelGroup(ChannelGroupRows, TreeItemRows[str]):
    """One channel's section in the Qt sidebar, backed by its persistent `ConversationRow`
    item. Implements the `ChannelGroupRows` contract so `ChangedChannels` and
    `ChangedThreads` dispatch directly through `GroupedSidebar.apply_comms` without a full
    tree rebuild — only the affected header + member thread rows touch Qt.
    """

    def __init__(self, sidebar: Sidebar, name: str, row: ConversationRow) -> None:
        self.sidebar = sidebar
        self.name = name
        self.row = row
        self.channel: ChannelRowModel = UnpaintedChannel(name)
        # Per-member thread rows this group currently shows, by thread key (KeyedRows.rows).
        self.rows: dict[str, ThreadLine] = {}

    @property
    def sort_choice(self) -> QtChannelSortControl:
        """The channel's member order, which its line ends in."""
        return self.row.sort_choice

    @property
    def member_keys(self):
        model_state = self.sidebar.model_state
        if not model_state.shows_model():
            return ()
        channel_row = model_state.shown.channels.rows.get(self.name)
        return (self.sidebar.filter.matching(self.sidebar.listed_members(model_state.shown, self.name, channel_row))
                if channel_row is not None else ())

    @property
    def unread_counts(self):
        return self.sidebar.window.settings.sidebar.unread_counts

    def sync_members(self, changed: frozenset[str]) -> None:
        """Reconcile this channel's thread rows against the model through the shared
        `KeyedRows.reconcile_keys`, as Textual's ChannelGroup does."""
        if self.sidebar.model_state.shows_model():
            self.reconcile_keys(self.member_keys, changed=changed)

    def accepts_members(self) -> bool:
        return self.sidebar.model_state.shows_model()

    # KeyedRows: which rows exist and how each paints

    def should_mount(self, key: str) -> bool:
        return key in self.sidebar.model_state.shown.threads.rows

    def create_row(self, key: str) -> ThreadLine:
        return ThreadLine(KnownThreadTarget(key, self.sidebar.model_state.shown.threads.rows[key].incarnation))

    def update_row(self, key: str, row: ThreadLine) -> None:
        shown = self.sidebar.model_state.shown
        thread = shown.threads.rows.get(key)
        if thread is None:
            return
        channel = shown.channels.rows.get(self.name)
        row.present_thread(thread, pinned=channel is not None and key in channel.pinned_members,
                           action_status=self.sidebar.window.thread_actions.pending.get(key),
                           counts=self.sidebar.window.settings.sidebar.unread_counts)

    @property
    def parent(self) -> ChannelLine:
        """TreeItemRows: the channel's own line holds its thread lines."""
        return self.row


class MemberSearch(MemberSearchField, QtSidebarSearch):
    """The search under a bar's channel tree."""

    def __init__(self, searched: DrawsChannels) -> None:
        super().__init__(searched.filter)
        self.searched = searched
        self.answer_keys(searched.window.action_keys)
        self.hide()
        searched.itemExpanded.connect(self.follow_item)
        searched.itemCollapsed.connect(self.follow_item)

    def follow_item(self, _item: QTreeWidgetItem) -> None:
        self.follow_channel()

    @property
    def channel_open(self) -> bool:
        parent = self.searched.channels_parent
        return any(parent.child(index).narrows_members for index in range(parent.childCount()))

    def show_field(self, shown: bool) -> None:
        self.setVisible(shown)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.paint_theme(self.searched.window.renderer)

    def close_activity(self) -> None:
        """The field observes nothing of its own."""

    def mount(self) -> None:
        """Nor does it start anything once its view shows."""


class DrawsChannels(SearchedChannels):
    """A tree that draws channels, each over the members its search leaves: the sidebar's, a
    channel's bar, and the thread's own channel in a thread's bar."""

    @cached_property
    def filter(self) -> SidebarFilter:
        search = SidebarFilter()
        search.subscribe(self.filter_changed)
        return search

    @cached_property
    def search(self) -> MemberSearch:
        """The field that writes the filter, under the tree."""
        return MemberSearch(self)

    @abstractmethod
    def filter_changed(self, _text: str) -> None:
        """Every row may newly match or stop matching."""

    @property
    def channels_parent(self) -> QTreeWidgetItem:
        """What the channel lines are drawn under."""
        return self.invisibleRootItem()

    def channel_line(self, name: str, channel: ChannelRowModel, counts) -> ChannelLine:
        return ChannelLine.of(name, channel, counts=counts)

    def draw_channels(self, model: SidebarModel, lines: KeptLines) -> None:
        pending = self.window.thread_actions.pending
        counts = self.window.settings.sidebar.unread_counts
        for name, channel in self.shown_channels(model).items():
            members = self.filter.matching(self.listed_members(model, name, channel))
            if not self.keeps_channel(name, members):
                continue
            with lines.group(self.channel_line(name, channel, counts)) as group:
                for member in members:
                    group.keep(ThreadLine.of(
                        member, model.threads.rows[member], pinned=member in channel.pinned_members,
                        action_status=pending.get(member), counts=counts))


class RowFittedTree(FittedRowTree):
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


class QtSidebarBuses(BusListing, RowFittedTree, ConversationRows):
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


class PresentedSidebarModel(ABC):
    """Sidebar model presented to update window channel order and tabs."""

    def sync_window_order(self, owner: Sidebar) -> None:
        pass

    @classmethod
    def from_optional(cls, value: SidebarModel | None) -> PresentedSidebarModel:
        return AbsentPresentedSidebarModel() if value is None else HeldPresentedSidebarModel(value)


@dataclass(frozen=True)
class AbsentPresentedSidebarModel(PresentedSidebarModel):
    """Absent `PresentedSidebarModel` carrying no value."""


@dataclass(frozen=True)
class HeldPresentedSidebarModel(PresentedSidebarModel):
    """Held `PresentedSidebarModel` carrying its present value."""

    value: SidebarModel

    def sync_window_order(self, owner: Sidebar) -> None:
        owner.window.channel_sort.update_order(self.value.observation.channel_order())
        owner.window.paint_tabs()


class ChannelTreeSidebar(FindsOpenViews, QtWorkspaceHosted, DrawsChannels, SidebarStateMachine, ConversationRows):
    """A channel-tree view over the shared sidebar model: channels as expandable `ChannelLine`
    groups with `HeaderLineControl` + sort controls, members as `ThreadLine`s with live waving
    names and `HeldRowMenu`, reconciled incrementally through `SidebarStateMachine` and
    `QtChannelGroup`. `Sidebar` renders all channels; `ChannelActivitySidebar` reuses this
    exact widget scoped to the currently selected channel."""

    navigation: NavigationRefresh = NoopNavigation()
    groups: dict[str, QtChannelGroup]
    open_views: dict[str, str]

    def __init__(self, window: ClientApplication, parent: QWidget | None = None) -> None:
        super().__init__(window, parent)
        self.groups = {}
        self.open_views = {}
        self.held_menu = HeldRowMenu(self, self)

    def filter_changed(self, _text: str) -> None:
        """All rows, as Textual's search follower re-syncs every group."""
        self.present(change=AllSidebarRows(), reorder=True)

    @property
    def app(self) -> ClientApplication:
        """The application, as a Textual sidebar's `app` names it for the shared readers
        (`FindsOpenViews`, `NavigationTarget.menu_context`)."""
        return self.window

    def accepts_observation(self) -> bool:
        """Skip rebuilding QTreeWidget items while hidden; `showEvent` catches up from `Behind`."""
        return self.isVisible()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.present()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        super().hideEvent(event)
        self.present()

    def coordination_access(self):
        return self.window.coordination_access

    def show_status(self, text: str) -> None:
        """Subclasses that display an observation status row override this."""

    def hide_status(self) -> None:
        """Subclasses that display an observation status row override this."""

    def present(self, **changes: object) -> None:
        """Run the shared state transition, whose model change reaches `sync`. A bare present
        (each observation, a show) draws no rows: rows change only through the change the state
        machine hands `sync`, as Textual's sidebar draws them. Redrawing every channel and
        thread here on each observation was 17% of the phone's UI thread during a burst of
        arrivals (2026-11-18)."""
        super().present(**changes)
        model = self.model_state.shown if self.model_state.shows_model() else self.model_state.retained_model()
        if model is None and self.groups:
            self.groups = {}
            self.redraw(lambda top: None)
        self.after_present(PresentedSidebarModel.from_optional(model))

    def after_present(self, model: PresentedSidebarModel) -> None:
        """Hook after `present` finishes."""

    def sync(self, *, change: SidebarChange, reorder: bool = False) -> None:
        """Apply the change the shared state machine handed over. A partial one that keeps
        the channels' order touches only its header and member rows (`apply_comms`); every
        other one (all rows, a channel added, removed or moved) draws the tree again in
        place, keeping each still-wanted line's item."""
        if not self.model_state.shows_model():
            return
        model = self.model_state.shown

        def full_redraw() -> None:
            def draw(top: KeptLines) -> None:
                self.draw_leading_rows(top)
                self.draw_channels(model, top)
            self.redraw(draw)
            # The redraw rebuilt the channel items; the groups bind to the new ones so the next
            # partial change operates on live children.
            self._rebind_groups_from_tree(model)

        change.sync_sidebar(self, self.shown_channels(model), reorder=reorder, full_redraw=full_redraw)
        self.after_sync()

    def after_sync(self) -> None:
        """Hook after `sync` applies a change."""

    def model_replaced(self) -> None:
        """Clear rows before the new observation's redraw lands; the next `present` will
        repaint the new model's rows."""
        self.groups = {}
        self.redraw(lambda top: None)

    def reconcile_members(self):
        """Textual holds a DOM-level sync boundary here; Qt touches items directly."""
        return nullcontext()

    def draw_leading_rows(self, top: KeptLines) -> None:
        """Rows drawn before the channel groups (status and New Session in the all-channels sidebar)."""

    def _rebind_groups_from_tree(self, model: SidebarModel) -> None:
        """Index the groups against the tree a wholesale redraw left. The redraw keeps a
        wanted line's item (`redraw`), so a channel whose row is still the one its group holds
        keeps that group and its header control, repainted from the row as drawn now; only a
        channel whose row is new builds a group. Building one makes its header's widgets, and
        on a phone a redraw arrives with each bus change, so rebuilding them all every time
        stalled the window for each change."""
        channel_models = model.channels.rows
        root = self.invisibleRootItem()
        previous = self.groups
        rebuilt: dict[str, QtChannelGroup] = {}
        for index in range(root.childCount()):
            root.child(index).rebind_group_into(self, channel_models, previous, rebuilt)
        self.groups = rebuilt


class Sidebar(ChannelTreeSidebar):
    """The all-channels sidebar: every channel (filtered by search), each opening to its
    threads, with the observation status row and New Session entry at the top."""

    def __init__(self, window: ClientApplication) -> None:
        super().__init__(window)
        self._status_text: str | None = None

    def shows_sidebar(self) -> bool:
        """Keep Core's sidebar observation stream live while bound, even when the drawer is
        collapsed, so tab badges, channel order and zero-RPC channel opens stay current while
        `accepts_observation()` defers QTreeWidget rebuilds until the drawer opens."""
        return self.model_state.retained_model() is not None

    def show_status(self, text: str) -> None:
        """Record the status; `after_present` paints it in place."""
        self._status_text = text

    def hide_status(self) -> None:
        self._status_text = None

    def model_replaced(self) -> None:
        self._status_text = None
        super().model_replaced()

    def after_present(self, model: PresentedSidebarModel) -> None:
        self._refresh_status_only()
        model.sync_window_order(self)

    def draw_leading_rows(self, top: KeptLines) -> None:
        if self._status_text is not None:
            top.keep(StatusSection(self._status_text))
        top.keep(NewSessionRow())

    def _refresh_status_only(self) -> None:
        """Update just the status row at the top of the tree in place, without touching
        the channel subtrees that a targeted sync just redrew."""
        root = self.invisibleRootItem()
        for index in range(root.childCount()):
            item: SidebarItem = root.child(index)
            if item.update_status_in(root, SidebarStatusText.from_optional(self._status_text)):
                return
        if self._status_text is not None:
            target = StatusSection(self._status_text)
            root.insertChild(0, target)
            target.placed()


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
        if self.parentWidget() is not None and self.model_state.shows_model():
            self.setVisible(self.topLevelItemCount() > 0)

    def after_sync(self) -> None:
        self.fit_rows()

    def after_present(self, model: PresentedSidebarModel) -> None:
        self.fit_rows()

    def close_activity(self) -> None:
        self.stop_showing()
        self.retire_all()
