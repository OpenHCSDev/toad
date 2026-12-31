"""The Qt sidebar's tree of lines: the items, the trees that hold them and the channel tree
(`ChannelTreeSidebar`) the All bar and the bars beside a composer share."""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager, nullcontext
from functools import cached_property, partial
from typing import ClassVar, Self

import shiboken6
from agent_comms.messaging.channel_targets import (
    ChannelSelection,
    NoChannel,
    OneChannel,
)
from agent_comms.messaging.display_order import ThreadSort
from agent_comms.ui_model.sidebar import ChannelRowModel, SidebarModel
from pyqt_reactive.widgets.shared.list_item_delegate import (
    LAYOUT_ROLE,
    MultilinePreviewItemDelegate,
)
from pyqt_reactive.widgets.shared.styled_text_layout import Segment, StyledTextLayout
from PySide6.QtCore import (
    QEvent,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QRect,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QPainter,
)
from PySide6.QtWidgets import (
    QHeaderView,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)
from toad.keyed_rows import KeyedRows
from ui_theme.scheme import AlternateRowToneColour, SidebarToneColour, ThemeColour

from toad.client import platform as toad_platform
from toad.client.application import ClientApplication
from toad.client.application_actions import MenuActionRun, NewSessionControl
from toad.client.bus_selection import BusListing
from toad.client.line_blocks import MutedRole
from toad.client.menu_entry import MenuEntry
from toad.client.sidebar_filter import (
    MemberSearchField,
    SearchedChannels,
    SidebarFilter,
)
from toad.client.sidebar_lines import (
    DetailedLine,
    HeaderLine,
    LineMenuTree,
    MemberGroupLine,
    OpensCollapsed,
    SidebarStatusLine,
    TargetLine,
)
from toad.client.sidebar_models import UnpaintedChannel
from toad.client.sidebar_state import SidebarStateMachine
from toad.client.theme_tones import WorkspaceTabTones
from toad.navigation_target import KnownThreadTarget, NavigationTarget, channel_target
from toad.qt.channel_sort import QtChannelSortControl
from toad.qt.disclosure_tree import QtDisclosureTree
from toad.qt.hints import QtCallbackHintTarget
from toad.qt.lines import QtLineRenderer
from toad.qt.menu import QtMenu
from pyqt_reactive.widgets.layout_metrics import UiGap
from toad.qt.name_wave import QtClockedWave, QtWaveHintView
from toad.qt.qt_types import paint_rounded_rect
from toad.qt.name_wave_delegate import QtNameWaveDelegate
from toad.qt.sidebar_panel import QtSidebarSearch
from toad.qt.workspace_frame import QtWorkspaceHosted
from toad.setting_choices import UnreadCount
from toad.sidebar_changes import AllSidebarRows, SidebarChange
from toad.sidebar_contracts import ChannelGroupRows, FindsOpenViews, NavigationRefresh
from toad.sidebar_rows import (
    RowAge,
    ChannelLineText,
    ChannelRowFace,
    ThreadLineText,
    ThreadRowFace,
)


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


class SidebarItem(DetailedLine, QTreeWidgetItem):
    """One line of the sidebar tree, the shared `DetailedLine` (Textual's `DetailedRow`):
    its title after its status prefix, its detail indented under it; a tap activates it."""

    key: str
    animation: object | None = None
    wave_active: bool = False
    drawn: tuple[str, str, str, str] = ("", "", "", "")
    _painted_tone: QBrush | None = None
    _fitted_layout: tuple[str, str, str, str] | None = None
    _disclosure_state: int = 0
    _sort_pill_text: str = ""
    _sort_pill_width: int = 0
    _spinner_glyph: tuple[str, str] = ("", "")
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

    def open_sort_menu(self, anchor: QRect) -> None:
        """Open this line's trailing sort menu at ``anchor`` when it owns one."""

    def toggle_disclosure(self) -> None:
        """Toggle this item's expanded state when its disclosure button is pressed."""
        self.setExpanded(not self.isExpanded())

    def expansion_changed(self, expanded: bool) -> None:
        """Record a user's expand/collapse choice when this line persists its tree state."""

    def wave_span(self) -> tuple[tuple[int, int], ...]:
        """The title characters the name wave covers now; none for a line that is not
        waving (`ConversationRow` waves while its thread works)."""
        return ()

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

    def update_status_in(self, root: QTreeWidgetItem, text: str) -> bool:
        """If this item is the sidebar's status row, update it with `text` and return True."""
        return False

    def clear_status_in(self, root: QTreeWidgetItem) -> bool:
        """If this item is the sidebar's status row, remove it from `root` and return True."""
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

    _painted_rgba: int = 0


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


class QtStripHeadLine(OpensCollapsed, GroupItem):
    """The line heading a conversation's channel/thread strip (`SelectedChannelLine`, `ThreadHeadLine`)."""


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


class QtOpenSidebarSection(SidebarSection, OpensExpandedItem):
    """A titled sidebar section whose open/closed state follows `OpensExpandedItem`."""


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

    def update_status_in(self, root: QTreeWidgetItem, text: str) -> bool:
        title, detail = self.status_rows(text)
        self.draw("", title, detail, text)
        return True

    def clear_status_in(self, root: QTreeWidgetItem) -> bool:
        root.takeChild(root.indexOfChild(self))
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

    def show_busy(self, busy: bool) -> None:
        """Whether what the line names works now; a placed line waves at once, an unplaced
        one when `placed` finds it."""
        self.busy = busy
        if self.treeWidget() is not None:
            self.follow_activity(busy)

    def wave_clock(self):
        return self.treeWidget().window.animation_clock

    def _live_tree(self) -> ConversationRows | None:
        if not shiboken6.isValid(self):
            return None
        tree = self._tree
        if tree is None:
            tree = self.treeWidget()
            if tree is None:
                return None
            self._tree = tree
        return tree if shiboken6.isValid(tree) else None

    def wave_visible(self) -> bool:
        tree = self._tree
        if tree is not None and not tree._shown_on_screen:
            return False
        tree = self._live_tree()
        if tree is None or not tree._shown_on_screen:
            return False
        return self in tree._visible_row_rects()

    def repaint_wave(self) -> None:
        tree = self._live_tree()
        if tree is not None:
            rect = tree._visible_row_rects().get(self)
            if rect is not None and not rect.isEmpty():
                tree.viewport().update(rect)

    def wave_cells(self) -> tuple[tuple[int, int], ...]:
        """Sweep just the fitted title. The gutter, sort pill and empty space carry no ink."""
        fitted = self._fitted_layout
        if fitted is None or self._live_tree() is None:
            return ()
        name, prefix, _, _ = fitted
        return self.band_spans(self.wave_frame(), len(prefix) + len(name))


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
    def of(cls, name: str, thread, channel: ChannelRowModel, *, since: float, action_status: str,
           counts: type[UnreadCount]) -> ThreadLine:
        line = cls(KnownThreadTarget(name, thread.incarnation))
        line.present_member(thread, channel, since=since, action_status=action_status, counts=counts)
        return line

    def present_member(self, thread, channel: ChannelRowModel, *, since: float, action_status: str,
                       counts: type[UnreadCount]) -> None:
        """The line as a member of `channel`: its pin there, and its age on the channel's
        own sort clock, so the time shown is the time the list is ordered by."""
        name = self.target_name
        self.present_thread(thread, pinned=name in channel.pinned_members, action_status=action_status,
                            counts=counts, age=RowAge.of(since))

    def show_thread_text(self, text: ThreadLineText) -> None:
        self.draw(text.badge, text.pin + text.name, text.detail, text.tooltip)
        self.show_busy(text.busy)


class ChannelEntry(ChannelRowFace, ConversationRow):
    """A channel's line: the shared channel line text (`ChannelRowFace`)."""

    def channel_selection(self) -> ChannelSelection:
        return OneChannel(self.target_name)

    @classmethod
    def of(cls, name: str, channel, *, counts: type[UnreadCount]) -> ChannelEntry:
        line = cls(channel_target(name))
        line.present_channel(channel, counts=counts)
        return line

    line_text = ChannelLineText("", "", UnpaintedChannel(""), "")

    def show_channel_text(self, text: ChannelLineText) -> None:
        self.line_text = text
        self._spinner_glyph = ("", "")
        self.draw(text.badge, text.label, text.channel.summary(0.0), text.tooltip)
        self.show_busy(text.channel.active)

    def repaint_wave(self) -> None:
        """Advance the spinner glyph on the channel's detail line without calling `draw()` /
        `fit()` / `setData(LAYOUT_ROLE)` so `QtNameWaveDelegate` serves every wave + spinner
        frame from its cached row images instead of re-shaping `QTextLayout`s at 60–120 Hz."""
        text = self.line_text
        base = text.channel.summary(0.0)
        current = text.channel.summary(self.wave_phase())
        self._spinner_glyph = (
            (base[:1], current[:1]) if (base and current and base[1:] == current[1:]) else ("", "")
        )
        super().repaint_wave()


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

    def _sort_menu_anchor(self) -> QRect:
        tree = self.treeWidget()
        if tree is None:
            return QRect()
        item_rect = tree.visualItemRect(self)
        pill = tree.sort_pill_rect(self, item_rect)
        if not pill.isEmpty():
            return QtMenu.anchor_in(tree.viewport(), pill)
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

    def open_sort_menu(self, anchor: QRect) -> None:
        if self.sort_choice is not None:
            self.sort_choice.open_choices(anchor=anchor)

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


class ConversationRows(QtWaveHintView, LineMenuTree, QtDisclosureTree):
    """A tree of Toad's conversation rows in the theme's sidebar tones, every other row a
    step off: pyqt-reactive's preview delegate paints each row's unread badge and label with
    its summary under it in muted text; a tap activates the line."""

    _tone_batch_depth = 0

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
                    anchor = QtMenu.anchor_in(vp, pill)
                    targets.append(QtCallbackHintTarget(vp, sx, sy, lambda it=item, rect=anchor: it.open_sort_menu(rect)))
        return targets

    def context_menu_hint_items(self):
        vp = self.viewport()
        return [
            (vp, QPoint(rect.left() + 4, rect.top() + 2), rect.center())
            for _item, rect in self._visible_row_items()
        ]

    def __init__(self, window: ClientApplication, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._dirty_data_parents: set[QTreeWidgetItem] = set()
        self._dirty_tone_parents: dict[int, tuple[QTreeWidgetItem, int]] = {}
        self._restoring_expansion = 0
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
        self._visible_rows_cache: dict[QTreeWidgetItem, QRect] | None = None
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
            + renderer.scrollbar_sheet(fixed_thickness=False)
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
            paint_rounded_rect(painter, pill_rect, 3.0, self._sort_hover_bg)
        painter.setFont(self.font())
        painter.setPen(self._sort_hover_ink if hovered else self._sort_ink)
        painter.drawText(pill_rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.restore()

    def sort_pill_hit_rect(self, item: SidebarItem, item_rect: QRect) -> QRect:
        """Hit box for tapping a channel row's sort pill: spans the full row height and
        extends to the right edge with extra left margin so thumb taps on mobile land cleanly."""
        pill = self.sort_pill_rect(item, item_rect)
        if pill.isEmpty():
            return QRect()
        extra = toad_platform.host.input_modality.pill_hit_margin
        left = max(item_rect.left(), pill.left() - extra)
        return QRect(left, item_rect.top(), item_rect.right() - left + 1, item_rect.height())

    def _sort_index_at(self, pos: QPoint):
        index = self.indexAt(pos)
        if not index.isValid():
            return None
        item = self.itemFromIndex(index)
        if item is None or not item._sort_pill_text:
            return None
        if self.sort_pill_hit_rect(item, self.visualRect(index)).contains(pos):
            return index
        return None

    def _sync_active_sort_item(self) -> None:
        if self._pressed_sort.isValid():
            self._sort_active_item = self.itemFromIndex(self._pressed_sort)
        elif self._hovered_sort.isValid():
            self._sort_active_item = self.itemFromIndex(self._hovered_sort)
        else:
            self._sort_active_item = None

    def _sort_hit(self, event):
        return self._sort_index_at(event.position().toPoint())

    def _set_sort_slot(self, attr: str, next_index: QPersistentModelIndex) -> QPersistentModelIndex:
        previous: QPersistentModelIndex = getattr(self, attr)
        if next_index == previous:
            return previous
        setattr(self, attr, next_index)
        self._sync_active_sort_item()
        for index in (previous, next_index):
            if index.isValid():
                self.viewport().update(self.visualRect(index))
        return previous

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and (hit := self._sort_hit(event)) is not None:
            self._set_sort_slot("_pressed_sort", QPersistentModelIndex(hit))
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._pressed_sort.isValid():
            pressed = self._set_sort_slot("_pressed_sort", QPersistentModelIndex())
            item = self.itemFromIndex(pressed)
            hit = self._sort_hit(event)
            if item is not None and hit is not None and hit == pressed:
                rect = self.visualRect(pressed)
                pill = self.sort_pill_rect(item, rect)
                anchor = QtMenu.anchor_in(self.viewport(), pill if not pill.isEmpty() else rect)
                item.open_sort_menu(anchor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._sort_hit(event) is not None:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._hover_tracks_disclosure:
            hit = self._sort_hit(event)
            next_hover = QPersistentModelIndex(hit) if hit is not None else QPersistentModelIndex()
            if next_hover != self._hovered_sort:
                self._set_sort_slot("_hovered_sort", next_hover)
                if next_hover.isValid():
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

    def wave_view_clock(self):
        return self.window.animation_clock

    def waves_moved(self) -> None:
        """Scrolled, laid out, resized, shown, hidden or expanded: the visible rows are read
        again, and the clock looks at the waves on them."""
        self._visible_rows_cache = None
        super().waves_moved()

    def _visible_row_rects(self) -> dict[QTreeWidgetItem, QRect]:
        """Cached map of visible items to their viewport rects; recomputed once per scroll,
        resize, or structural change in O(visible rows) so both `wave_visible()` and
        `repaint_wave()` skip per-item C++ `visualItemRect` calls on every wave tick."""
        cached = self._visible_rows_cache
        if cached is not None:
            return cached
        visible: dict[QTreeWidgetItem, QRect] = {}
        if self._shown_on_screen:
            vp_rect = self.viewport().rect()
            item = self.itemAt(0, 0)
            while item is not None:
                rect = self.visualItemRect(item)
                if rect.top() > vp_rect.bottom():
                    break
                if not rect.isEmpty() and rect.intersects(vp_rect):
                    visible[item] = rect
                item = self.itemBelow(item)
        self._visible_rows_cache = visible
        return visible

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # type: ignore[override]
        self.waves_moved()
        super().scrollContentsBy(dx, dy)

    def doItemsLayout(self) -> None:  # type: ignore[override]
        self.waves_moved()
        super().doItemsLayout()

    def _row_tone_brush(self, tone: type[ThemeColour]) -> QBrush:
        brush = self._tone_brushes.get(tone)
        if brush is None:
            brush = self._tone_brushes[tone] = QBrush(QColor(self.window.renderer.theme(tone)))
        return brush

    def dataChanged(  # noqa: N802 - Qt virtual method name
        self, top_left: QModelIndex, bottom_right: QModelIndex, roles: Sequence[int] = (),
    ) -> None:
        """Keep model notifications intact; defer this view's geometry work within a row batch."""
        if self._tone_batch_depth and top_left.isValid() and bottom_right.isValid():
            parent_index = top_left.parent()
            parent = self.itemFromIndex(parent_index) if parent_index.isValid() else self.invisibleRootItem()
            self._dirty_data_parents.add(parent)
            return
        super().dataChanged(top_left, bottom_right, roles)

    @contextmanager
    def batching_row_tones(self) -> Iterator[None]:
        """Coalesce row-tone painting and native data-change layout across a tree update.

        Structural model signals still reach Qt immediately. Tooltip, text and tone writes
        reach other model subscribers normally; this view handles their final row ranges
        once per affected parent, after the outermost batch has finished painting tones.
        """
        self._tone_batch_depth += 1
        try:
            yield
        finally:
            try:
                if self._tone_batch_depth == 1 and self._dirty_tone_parents:
                    dirty_tones = tuple(self._dirty_tone_parents.values())
                    self._dirty_tone_parents.clear()
                    for parent, start in dirty_tones:
                        if shiboken6.isValid(parent) and parent.treeWidget() is self:
                            self._paint_children_tones(parent, start)
                    self.waves_moved()
            finally:
                self._tone_batch_depth -= 1
                if self._tone_batch_depth == 0:
                    dirty_parents = tuple(self._dirty_data_parents)
                    self._dirty_data_parents.clear()
                    model = self.model()
                    for parent in dirty_parents:
                        if (shiboken6.isValid(parent) and parent.treeWidget() is self
                                and parent.childCount()):
                            parent_index = self.indexFromItem(parent)
                            super().dataChanged(
                                model.index(0, 0, parent_index),
                                model.index(parent.childCount() - 1, self.columnCount() - 1, parent_index),
                                (),
                            )

    def _sync_item_disclosure(self, item: SidebarItem) -> None:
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
        if parent is not self.invisibleRootItem():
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
        self.waves_moved()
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
        self.waves_moved()
        self._sync_item_disclosure(item)
        self._fit_expanded_children(item)
        if self._restoring_expansion == 0:
            item.expansion_changed(True)

    def _on_item_collapsed(self, item: SidebarItem) -> None:
        self.waves_moved()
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
        self.waves_moved()
        vp = self.viewport()
        self._paint_vp_width = vp.width()
        self._paint_dpr = vp.devicePixelRatioF()
        self._paint_active = self.isActiveWindow()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._shown_on_screen = False
        self.waves_moved()
        super().hideEvent(event)

    def changeEvent(self, event) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.ActivationChange:
            self._paint_active = self.isActiveWindow()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        """A new width fits every currently visible line's text again; collapsed groups fit
        lazily on expansion."""
        super().resizeEvent(event)
        self.waves_moved()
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

    sidebar: ChannelTreeSidebar

    def __init__(self, sidebar: ChannelTreeSidebar, name: str, row: ConversationRow) -> None:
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
        shown = self.sidebar.model_state.current_model()
        if shown is None:
            return ()
        channel_row = shown.channels.rows.get(self.name)
        return (self.sidebar.filter.matching(self.sidebar.listed_members(shown, self.name, channel_row))
                if channel_row is not None else ())

    @property
    def unread_counts(self):
        return self.sidebar.window.settings.sidebar.unread_counts

    def sync_members(self, changed: frozenset[str]) -> None:
        """Reconcile this channel's thread rows against the model through the shared
        `KeyedRows.reconcile_keys`, as Textual's ChannelGroup does."""
        self.sidebar.model_state.sync_member_group(self, changed)

    def accepts_members(self) -> bool:
        return self.sidebar.model_state.current_model() is not None

    # KeyedRows: which rows exist and how each paints

    def should_mount(self, key: str) -> bool:
        return key in self.sidebar.model_state.shown.threads.rows

    def create_row(self, key: str) -> ThreadLine:
        return ThreadLine(KnownThreadTarget(key, self.sidebar.model_state.shown.threads.rows[key].incarnation))

    def update_row(self, key: str, row: ThreadLine) -> None:
        shown = self.sidebar.model_state.shown
        thread = shown.threads.rows.get(key)
        channel = shown.channels.rows.get(self.name)
        if thread is None or channel is None:
            return
        row.present_member(thread, channel,
                           since=self.sidebar.member_sort_time(shown, self.name, key),
                           action_status=self.sidebar.window.thread_actions.pending.get(key, ""),
                           counts=self.sidebar.window.settings.sidebar.unread_counts)

    @property
    def parent(self) -> ConversationRow:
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

    window: ClientApplication

    def channel_thread_sort(self, name: str) -> type[ThreadSort]:
        return self.window.channel_thread_sort(name)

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
                        member, model.threads.rows[member], channel,
                        since=self.member_sort_time(model, name, member),
                        action_status=pending.get(member, ""), counts=counts))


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
        model = self.model_state.displayed_model()
        if model is None and self.groups:
            self.groups = {}
            self.redraw(lambda top: None)
        self.after_present()
        if model is not None:
            self.after_present_model(model)

    def after_present(self) -> None:
        """Hook after `present` finishes."""

    def after_present_model(self, model: SidebarModel) -> None:
        """Hook after `present` finishes with an active or retained `SidebarModel`."""

    def sync(self, *, change: SidebarChange, reorder: bool = False) -> None:
        """Apply the change the shared state machine handed over. A partial one that keeps
        the channels' order touches only its header and member rows (`apply_comms`); every
        other one (all rows, a channel added, removed or moved) draws the tree again in
        place, keeping each still-wanted line's item."""
        model = self.model_state.current_model()
        if model is None:
            return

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

    def after_present(self) -> None:
        self._refresh_status_only()

    def after_present_model(self, model: SidebarModel) -> None:
        self.window.channel_sort.update_order(model.observation.channel_order())
        self.window.paint_tabs()

    def draw_leading_rows(self, top: KeptLines) -> None:
        if self._status_text is not None:
            top.keep(StatusSection(self._status_text))
        top.keep(NewSessionRow())

    def _refresh_status_only(self) -> None:
        """Update just the status row at the top of the tree in place, without touching
        the channel subtrees that a targeted sync just redrew."""
        root = self.invisibleRootItem()
        if self._status_text is None:
            for index in range(root.childCount()):
                item: SidebarItem = root.child(index)
                if item.clear_status_in(root):
                    return
            return
        for index in range(root.childCount()):
            item = root.child(index)
            if item.update_status_in(root, self._status_text):
                return
        target = StatusSection(self._status_text)
        root.insertChild(0, target)
        target.placed()
