"""Shared disclosure, row navigation and keyed tree presentation mechanics."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable, Collection, Iterable
from contextlib import contextmanager
from functools import (
    partial,
    wraps,
)
from itertools import islice
from time import perf_counter_ns
from typing import ClassVar
from textual.events import (
    Click,
    Mount,
)
from textual.layout import WidgetPlacement
from toad.sidebar_contracts import (
    MemberRows,
    TargetRows,
)

from metaclass_registry.mro_dispatch import handles
from toad.widget_actions import Activates
from textual._measurement import FLOW_HEIGHT, height_dependency
from textual.app import ComposeResult
from formbridge.navigation_commands import CursorCommand
from textual.navigation import MovesHorizontalCursor
from toad.widget_actions import HiddenActions, StepsVerticalCursor, VisibleActions
from textual.containers import Vertical, VerticalGroup
from textual import events
from textual._activation import (
    CallbackTarget,
    ContextActivation,
    PrimaryActivation,
)
from rich.segment import Segment
from rich.style import Style
from textual.content import Content
from textual.style import Style as TextualStyle
from textual.strip import Strip
from textual.geometry import Offset, Region, Size
from textual.layouts.vertical import VerticalLayout
from textual.reactive import reactive
from textual.widget import Widget
from textual.worker import Worker
from textual.widgets import Static

from toad.core.events import SessionSelected
from toad.native_style import EllipsisOverflow, NoWrap, PointerCursor, TwoRows
from toad.no_worker import NoWorker
from toad.widgets.side_bar import SideBar, SidebarVisibilityObserver
from toad.client.sidebar_filter import SidebarFilter
from textual import on
from ui_theme.effects import NEW_MESSAGE
from ui_theme.scheme import BlockCursorForegroundColour, ThemeColour

from toad.widgets.selection import HoverSelection, ViewLabel
from toad.core_event_carrier import CoreEventReceiver
from toad.widgets.keyed_rows import PlacedWidgetKeyedRows
from toad.navigation_target import NavigationTarget, NoTarget
from toad.sidebar_model_view import SidebarModelView
from toad.widgets.comms_menu import ActionMenu
from toad.tone_paint import AlternatingTone
from toad.widget_actions import OpenSelectedAction, OpensSelected
from toad.client.line_blocks import MutedRole
from toad.client.sidebar_lines import DetailedLine, HeaderLine, LineMenuTree, MemberGroupLine, RowTree, TargetLine, TreeDisclosure


class TargetTreeMember(HiddenActions):
    """A navigation control belongs to one required native tree. The tree is bound when the
    member mounts and released when it unmounts, so painting never walks the DOM to find it."""

    _bound_tree: TargetTree | None = None

    @on(events.Mount)
    def _bind_navigation_tree(self) -> None:
        self._bound_tree = self.query_ancestor(TargetTree)

    @on(events.Unmount)
    def _release_navigation_tree(self) -> None:
        self._bound_tree = None

    @property
    def navigation_tree(self) -> TargetTree:
        # Unmounted, the answer is the same as before: the ancestor search, which raises.
        return self._bound_tree or self.query_ancestor(TargetTree)

class HeaderSegment(ABC):
    """One stretch of a group's header line, painted from its group."""

    @abstractmethod
    def content(self, group: SidebarGroup) -> Content: ...

    async def click(self, row: GroupHeaderLine, event: events.Click) -> None:
        """A passive stretch leaves the click to the row's own handler."""

    def activation_targets(self, row: GroupHeaderLine, region: Region):
        """A hint over a passive stretch reaches the row's own effect."""
        return row.row_activation_targets(region)


class ActiveSegment(HeaderSegment):
    """A stretch whose click is its own action, not the row's."""

    def activation_targets(self, row: GroupHeaderLine, region: Region):
        return (CallbackTarget(row, row.segment_region(self), self.activate, arguments=(row,)),)

    async def click(self, row: GroupHeaderLine, event: events.Click) -> None:
        if event.button == 1:
            event.stop()
            event.prevent_default()
            await self.activate(row)

    @abstractmethod
    async def activate(self, row: GroupHeaderLine) -> None: ...


class Disclosure(TreeDisclosure, ActiveSegment):
    """The group's expanded/collapsed button; a click toggles its members.
    Inherits glyphs, button width and tones from `TreeDisclosure` so TUI and Qt match."""

    @classmethod
    def badge(cls, colours, expanded: bool) -> Content:
        style = TextualStyle(
            foreground=colours.colour(cls.disclosure_ink_colour),
            background=colours.colour(cls.disclosure_surface_tone),
            bold=True,
        )
        return Content.assemble(Content.styled(cls.disclosure_label(expanded), style), " ")

    def content(self, group: SidebarGroup) -> Content:
        return self.badge(group.row.app.colours, group.expanded)

    async def activate(self, row: GroupHeaderLine) -> None:
        row.header_group.toggle_members()


class TitleSegment(HeaderSegment):
    """The row's own title, truncated into the room the other segments leave."""

    def content(self, group: SidebarGroup) -> Content:
        return group.row.content


TITLE = TitleSegment()


class DetailedRow(DetailedLine, TwoRows, NoWrap, EllipsisOverflow):
    """A sidebar row whose second line is its own quieter detail, indented under the title
    (the shared `DetailedLine`, which Qt's `SidebarItem` draws too).

    Two rows wanted this independently: a thread's summary and a channel's agent counts.
    The newline and the muted ink are declared here once, so a row that grows a second
    line cannot invent its own spelling of one.
    """

    def detail(self) -> str:
        """The row's second line. A row with nothing to add leaves it blank."""
        return ""

    def with_detail(self, title: Content) -> Content:
        return Content.assemble(title, Content.styled(
            f"\n{self.detail_text(self.detail())}", self.app.colours.style(MutedRole)))


class GroupHeaderLine(HeaderLine, PointerCursor, Static):
    """A group's whole header line as one widget: its segments around the row's title.

    The line is the group's row, so a disclosure, a badge or a control costs a
    painted stretch, not a mounted widget.
    """

    content: Content
    _segment_ends: tuple[tuple[int, HeaderSegment], ...] = ()

    @property
    def header_group(self) -> SidebarGroup:
        return self.query_ancestor(SidebarGroup)

    def render(self) -> Content:
        group = self.header_group
        leading = [(segment, segment.content(group)) for segment in group.leading_segments]
        trailing = [(segment, segment.content(group)) for segment in group.trailing_segments]
        fixed = sum(content.cell_length for _, content in (*leading, *trailing))
        title = self.content.truncate(max(0, self.size.width - fixed), ellipsis=True, pad=True)
        pieces = (*leading, (TITLE, title), *trailing)
        ends, end = [], 0
        for segment, content in pieces:
            end += content.cell_length
            ends.append((end, segment))
        self._segment_ends = tuple(ends)
        return self.header_lines(Content.assemble(*(content for _, content in pieces)))

    def header_lines(self, line: Content) -> Content:
        """The segment line alone. A header that declares a detail line adds it."""
        return line

    def segment_at(self, x: int) -> HeaderSegment:
        return next((segment for end, segment in self._segment_ends if x < end), TITLE)

    def segment_span(self, segment: HeaderSegment) -> tuple[int, int]:
        start = 0
        for end, candidate in self._segment_ends:
            if candidate is segment:
                return start, end
            start = end
        return 0, self.size.width

    def segment_region(self, segment: HeaderSegment) -> Region:
        start, end = self.segment_span(segment)
        content = self.content_region
        return Region(content.x + start, content.y, end - start, 1)

    def emphasize(self, line: Strip, style: Style, y: int) -> Strip:
        """Only the title carries the row's emphasis; the arrow and controls keep their ink.

        Segments are the first line only, so a detail line beneath them is emphasised whole,
        the way an ordinary row's is.
        """
        if y:
            return line.apply_style(style)
        start, end = self.segment_span(TITLE)
        return Strip.join((line.crop(0, start), line.crop(start, end).apply_style(style),
                           line.crop(end, line.cell_length)))

    def primary_activation_targets(self, region: Region):
        """Each painted cell offers its own segment's effect, so hints reach every stretch."""
        return self.segment_at(region.x - self.content_region.x).activation_targets(self, region)

    def row_activation_targets(self, region: Region):
        return super().primary_activation_targets(region)

    @on(events.Click)
    async def on_click(self, event: events.Click) -> None:
        # Segments are measured from the painted content, not the row's padding.
        await self.segment_at(event.x - self.gutter.left).click(self, event)

    def expand_members(self, expanded: bool) -> None:
        group = self.header_group
        if group.expanded != expanded:
            group.toggle_members()


class GroupTitle(Activates, GroupHeaderLine, can_focus=True):
    """A group's title line that only names its members: activating it toggles them."""

    def activate(self) -> None:
        self.header_group.toggle_members()


class SidebarReaderLayout(VerticalLayout):
    """Native flow, preserving the viewport's reader before placements change."""

    @height_dependency(FLOW_HEIGHT)
    def arrange(self, parent: Widget, children: list[Widget], size: Size, greedy: bool=True):
        placements = super().arrange(parent, children, size, greedy)
        parent.query_ancestor(TargetTree).preserve_reader(placements)
        return placements


class SidebarMembers(VerticalGroup):
    """A group's member rows, indented under its disclosure."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.layout = SidebarReaderLayout()
        self.styles.margin = (0, 0, 0, RowTree.member_indent)


class RowReconciliation:
    """One sync's model membership and transferable native rows, never a retained cache."""

    def __init__(self, tree: TargetTree) -> None:
        demand = Counter(tree.filter.matching(tree.member_keys))
        self.listed = frozenset(demand)
        self.sources = {}
        requests = {}
        for group in tree.navigation_groups:
            wanted = frozenset(group.matching_keys)
            for key in wanted - group.rows.keys():
                requests.setdefault(group, set()).add(key)
            for key in group.rows:
                if key in wanted:
                    demand[key] -= 1
                else:
                    self.sources.setdefault(key, {})[group] = None
        # A thread can have simultaneous views. Keep only the native rows
        # needed by unfilled model slots; a removed duplicate must retire.
        self.sources = {
            key: dict.fromkeys(islice(groups, max(0, demand[key])))
            for key, groups in self.sources.items()
        }
        self.requests = requests

    @staticmethod
    def sync(method):
        @wraps(method)
        def synchronized(view, *args, **kwargs):
            with view.reconciliation_tree.reconcile_members():
                return method(view, *args, **kwargs)

        return synchronized

    def finish(self) -> None:
        for group, keys in self.requests.items():
            if any(self.sources.get(key) for key in keys):
                group.sync_members(frozenset(group.member_keys))

    def retains(self, key: str, group: SidebarGroup) -> bool:
        return key in self.listed and group in self.sources.get(key, ())

    def has_spare(self, key: str):
        return bool(self.sources.get(key))

    def take(self, key: str, destination: SidebarGroup):
        sources = self.sources.get(key)
        if not sources:
            return None
        source, _ = sources.popitem()
        row = source.rows.pop(key)
        row.reparent(destination.member_container)
        source.rows_changed()
        return row


class SidebarGroup[RowT: "ListedRow"](MemberGroupLine, MemberRows[str], TargetRows["CommsRow"], PlacedWidgetKeyedRows[str], VerticalGroup):
    """A common header/disclosure and optional bounded member viewport."""

    leading_segments: tuple[HeaderSegment, ...] = (Disclosure(),)
    trailing_segments: tuple[HeaderSegment, ...] = ()

    expanded = reactive(False, init=False)

    _rows_pending = False
    """A reconciliation ran out of its step and left rows unmounted."""

    _step_full = False
    """The step used up its budget, so the row it just reached is its last."""

    _row_mounting: Worker[None] | NoWorker = NoWorker()
    """The pending-row worker, or unscheduled work answering the same queries."""

    def __init__(
        self,
        row: GroupHeaderLine,
        *,
        expanded: bool,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.row = row
        self.rows: dict[str, RowT] = {}
        # The row is the group's whole header line, one row high across the group.
        row.styles.width = "1fr"
        row.styles.height = 1
        row.styles.text_wrap = "nowrap"
        self.member_container = SidebarMembers()
        self.expanded = expanded

    def compose(self) -> ComposeResult:
        yield self.row
        yield self.member_container

    @on(events.Mount)
    def on_mount(self) -> None:
        if self.accepts_members():
            self.sync_members(frozenset(self.member_keys))

    @property
    def members_open(self) -> bool:
        return self.expanded

    def show_members(self, shown: bool) -> None:
        self.expanded = shown
        self.sync_members(frozenset(self.member_keys))

    def accepts_toggle(self) -> bool:
        return self.accepts_members()

    def ready_for_member_sync(self) -> bool:
        return True

    def before_member_sync(self) -> None:
        """Hook run before reconciling member rows."""

    def after_member_sync(self) -> None:
        """Hook run after reconciling member rows."""

    def sync_members(self, changed: frozenset[str]) -> None:
        """Reconcile model-owned member rows and repaint the named members."""
        if not self.member_container.is_attached or not self.ready_for_member_sync():
            return
        self.before_member_sync()
        self.reconcile_rows(changed=changed)
        self.after_member_sync()

    def watch_expanded(self, previous: bool, expanded: bool) -> None:
        self.row.refresh(layout=False)
        if self.is_mounted:
            self.member_container.set_display_constraint(
                "members", self.members_visible
            )
            self.members_visibility_changed(previous, expanded)
            self.rows_changed()

    def members_visibility_changed(self, previous: bool, expanded: bool) -> None:
        """Specializations preserve existing reader intent across disclosure."""

    def header_navigation_rows(self) -> tuple:
        """The group header row when this group's header is itself a navigation destination."""
        return ()

    def header_rows_for_target(self, target: str) -> tuple:
        return ()

    @property
    def visible_rows(self):
        """Header and disclosed members in their native order."""
        if not self.accepts_navigation():
            return ()
        members = tuple(self.member_container.children) if self.members_visible else ()
        return (*self.header_navigation_rows(), *members)

    @property
    def navigation_rows(self):
        """Native-order destinations, excluding explanatory placeholder widgets."""
        return tuple(row for row in self.visible_rows if row.is_navigation_row())

    def rows_for_target(self, target: str):
        if not self.accepts_members():
            return ()
        member = self.rows.get(target)
        return (
            *self.header_rows_for_target(target),
            *((member,) if member is not None and member.is_navigation_row() else ()),
        )

    def accepts_navigation(self) -> bool:
        return self.display and self.accepts_members()

    def accepts_members(self):
        """Native membership is valid until this group starts retirement."""
        return self.is_attached and not self.is_leaving

    def keep_row(self, key: str) -> bool:
        return self.reconciliation_tree.row_reconciliation.retains(key, self)

    def should_mount(self, key: str) -> bool:
        if self.reconciliation_tree.row_reconciliation.has_spare(key):
            return True
        if not self.members_visible:
            return False
        if self._step_full:
            self._rows_pending = True
            return False
        # A step always mounts the row it reached, so every step makes progress.
        self._step_full = perf_counter_ns() >= self._row_deadline
        return True

    @abstractmethod
    def new_row(self, key: str):
        ...

    def create_row(self, key: str):
        spare = self.reconciliation_tree.row_reconciliation.take(key, self)
        return spare if spare is not None else self.new_row(key)

    def update_row(self, key: str, row: RowT) -> None:
        self.show_member(key, row)

    @property
    @abstractmethod
    def member_keys(self):
        """Keys listed by this group's current model, including hidden rows."""

    @property
    def reconciliation_tree(self):
        return self.query_ancestor(TargetTree)

    @property
    def matching_keys(self):
        tree = self.reconciliation_tree
        return tree.filter.matching(self.member_keys)

    @property
    def members_visible(self):
        return self.expanded or bool(self.reconciliation_tree.filter.text)

    @RowReconciliation.sync
    def reconcile_rows(self, *, changed: frozenset[str]):
        """Retain rows by identity; mount, remove and reorder only what differs.

        Neither a title/status change nor a selection repaint remounts the list.
        New rows are created and mounted in key order (the top of the list
        first) for one layout step's time; the rest follow a step's worth per
        frame, so each frame lays out and paints only the rows just added.
        """
        if not self.accepts_members():
            return ()
        keys = self.matching_keys
        tree = self.reconciliation_tree
        self.set_display_constraint("sidebar-search", tree.keeps_group(self, keys))
        self.member_container.set_display_constraint("members", self.members_visible)
        self._rows_pending = False
        self._step_full = False
        self._row_deadline = perf_counter_ns() + self.screen.LAYOUT_STEP_NS
        ordered = self.reconcile_keys(keys, changed=changed)
        if self._rows_pending and self._row_mounting.is_finished:
            self._row_mounting = self.run_worker(
                self._mount_pending_rows(), group="sidebar-rows"
            )
        return ordered

    async def _mount_pending_rows(self) -> None:
        """Mount the rows reconciliation left, a step's worth after each frame."""
        while self._rows_pending and self.accepts_members() and self.members_visible:
            self._rows_pending = False
            refreshed = asyncio.Event()
            self.call_after_refresh(refreshed.set)
            await refreshed.wait()
            if not self.accepts_members() or not self.members_visible:
                return
            # No model change: only the rows created now are painted.
            self.sync_members(frozenset())


class TargetTree(LineMenuTree, RowTree, HiddenActions, VisibleActions, StepsVerticalCursor, MovesHorizontalCursor,
                 Vertical, scopes={HiddenActions: (CursorCommand,)}):
    """Common row keyboard mechanics; specialized trees own data and state."""

    navigation_groups: Iterable[SidebarGroup]
    # The sidebar's search (`SidebarFilter`), which a searching tree takes from its sidebar
    # (`SearchFollower`); a tree outside one lists every row, in model order.
    filter: SidebarFilter = SidebarFilter()

    def sync_searched(self) -> None:
        """The search changed: every row may newly match or stop matching."""
        with self.reconcile_members():
            for group in self.navigation_groups:
                group.sync_members(frozenset(group.member_keys))

    def keeps_group(self, group: SidebarGroup, matching_keys: Collection) -> bool:
        """Whether a search leaves the group in the list."""
        return bool(matching_keys) or not self.filter.text

    def preserve_reader(self, placements: list[WidgetPlacement]) -> None:
        """A sidebar viewport may retain its reader across a native relayout."""

    _member_reconciliation = None
    _member_reconciliation_depth = 0

    @property
    def member_keys(self):
        return (key for group in self.navigation_groups for key in group.member_keys)

    @property
    def row_reconciliation(self):
        if not self._member_reconciliation_depth:
            raise RuntimeError("Row reconciliation requires an active member sync")
        if self._member_reconciliation is None:
            self._member_reconciliation = RowReconciliation(self)
        return self._member_reconciliation

    @contextmanager
    def reconcile_members(self):
        self._member_reconciliation_depth += 1
        try:
            yield
        finally:
            try:
                if (
                    self._member_reconciliation_depth == 1
                    and self._member_reconciliation is not None
                ):
                    self._member_reconciliation.finish()
            finally:
                self._member_reconciliation_depth -= 1
                if not self._member_reconciliation_depth:
                    self._member_reconciliation = None

    @property
    def reconciliation_tree(self):
        return self

    def show_row_menu(self, row: CommsRow, offset: Offset) -> None:
        """Draw the line's own menu (`TargetLine.menu_entries`) at the pointer: Qt's menu
        panel draws the same entries for the same line."""
        self.pointer_select(row, menu=True)
        title, screen, source = self.menu_title(row), self.app.screen, self.app.selected_session
        current = self.menu_still_current(row)

        async def read():
            entries = await row.menu_entries()
            if (not self.is_attached or self.app.selected_session is not source
                    or self.app.screen is not screen or not current()):
                return
            ActionMenu.offer(screen, Region.from_offset(offset, (0, 0)), title, entries)

        self.run_worker(read(), name='target-menu', group='target-menu', exclusive=True)

    def menu_title(self, row: CommsRow) -> str:
        return row.target_name

    def menu_still_current(self, row: CommsRow) -> Callable[[], bool]:
        """Whether the menu read for `row` may still be shown once it is read."""
        return lambda: True

    def copy_name(self, name: str) -> None:
        self.app.copy_to_clipboard(name)

    def row_selected(self, row: CommsRow) -> bool:
        """A tree that keeps no selected set selects no row."""
        return False

    def remember_row(self, row: CommsRow) -> None:
        """A tree that keeps no selected set has no anchor to remember."""

    def pointer_select(self, row: CommsRow, *, control: bool=False, shift: bool=False, menu: bool=False) -> None:
        """A tree that keeps no selected set ignores pointer selection."""

    def apply_selection(self) -> None:
        """A tree that keeps no selected set has nothing to prune."""

    @property
    @abstractmethod
    def navigation_root(self):
        ...

    def _visible_target(self) -> NavigationTarget:
        if (root := self.navigation_root) is None:
            return NoTarget()
        return self.app.workspace_sessions.visible_target(root)

    def row_current(self, row: CommsRow) -> bool:
        return self._visible_target().matches(row.target)

    def rows_for_target(self, target: NavigationTarget):
        return tuple(
            row for group in self.navigation_groups for row in target.rows_in(group)
        )

    @property
    def current_rows(self):
        target = self._visible_target()
        return tuple(
            row
            for group in self.navigation_groups
            if group.accepts_navigation()
            for row in target.rows_in(group)
            if row is group.row or group.members_visible
        )

    @handles(SessionSelected)
    def session_selected(self, event: SessionSelected) -> None:
        if not self.rows or (root := self.navigation_root) is None:
            return
        workspace = self.app.workspace_sessions
        previous = workspace.target_for_mode(event.previous_mode, root)
        current = workspace.visible_target(root)
        for row in set(self.rows_for_target(previous)).symmetric_difference(
            self.rows_for_target(current)
        ):
            row.paint_current()

    @property
    def rows(self) -> list[CommsRow]:
        return [
            row for group in self.navigation_groups for row in group.navigation_rows
        ]

    def action_cursor_right(self) -> None:
        """Right expands the focused header's members, as in any tree."""
        if (row := self.app.focused) in self.rows:
            row.expand_members(True)

    def action_cursor_left(self) -> None:
        """Left collapses them."""
        if (row := self.app.focused) in self.rows:
            row.expand_members(False)

    def step_vertical(self, direction: int) -> None:
        rows = self.rows
        if rows:
            focused = self.app.focused
            index = (
                rows.index(focused)
                if focused in rows
                else -1 if direction > 0 else len(rows)
            )
            row = rows[max(0, min(len(rows) - 1, index + direction))]
            self.focus_row(row)

    def focus_row(self, row: CommsRow) -> None:
        row.scroll_visible(animate=False, immediate=True)
        self.screen.set_focus(row, scroll_visible=False)

    def open_selected(self) -> None:
        if (row := self.app.focused) in self.rows:
            row.open_selected()


class CommsRow(
    TargetLine, TargetTreeMember, OpensSelected, PrimaryActivation, ContextActivation, CoreEventReceiver, HoverSelection, ViewLabel,
    scopes={HiddenActions: (OpenSelectedAction,)},
):
    """One interactive row: a channel or a thread."""

    text_fades = (NEW_MESSAGE,)
    highlight_foreground: ClassVar[type[ThemeColour]] = BlockCursorForegroundColour

    def highlight_ink(self, line: Strip) -> Strip:
        """A highlighted row's ink over every segment's own colour: a name, a muted detail or a
        badge left in its resting colour is unreadable on the highlight."""
        if not self.paint_highlighted:
            return line
        ink = Style(color=self.app.colours.colour(self.highlight_foreground).rich_color)
        return Strip(Segment.apply_style(list(line), post_style=ink), line.cell_length)

    def show_menu(self, sidebar: TargetTree, offset: Offset) -> None:
        sidebar.show_row_menu(self, offset)

    def context_activation(self, offset: Offset) -> None:
        self.show_menu(self.navigation_tree, offset)

    @property
    def menu_tree(self) -> TargetTree:
        return self.navigation_tree


    can_focus = True

    def focus_on_click(self) -> bool:
        # Pointer activation navigates; keyboard traversal still owns row focus.
        # Avoid restyling/repainting the departing transcript before Click runs.
        return False

    def __init__(self, target: NavigationTarget, label: str) -> None:
        super().__init__(Content(label))
        self.target = target

    @on(Mount)
    def on_mount(self) -> None:
        self.run_effect(NEW_MESSAGE)

    def is_navigation_row(self) -> bool:
        return self.is_attached and not self.is_leaving

    @property
    def current(self) -> bool:
        return self.is_navigation_row() and self.navigation_tree.row_current(self)

    @property
    def selected(self) -> bool:
        return self.is_navigation_row() and self.navigation_tree.row_selected(self)

    @property
    def paint_highlighted(self) -> bool:
        return self.selected or super().paint_highlighted

    def set_label(self, label: str) -> None:
        self.update(Content(label))

    def expand_members(self, expanded: bool) -> None:
        """A member row lists nobody; a group's header line overrides this."""

    @property
    def primary_activation(self):
        return self.open_selected

    def open_selected(self) -> None:
        self.navigation_tree.remember_row(self)
        self.app.run_worker(
            partial(self.app.workspace_sessions.navigation_owner().open_sidebar_target, self.target),
            group="sidebar-open",
        )

    @on(Click)
    def on_click(self, event) -> None:
        if event.button == 3:
            event.stop()
            self.context_activation(event.screen_offset)
            return
        if event.ctrl or event.shift:
            event.stop()
            self.navigation_tree.pointer_select(self, control=event.ctrl, shift=event.shift)
            return
        self.open_selected()


class ListedRow(CommsRow, AlternatingTone):
    """A row its list orders: it alternates on its family's tone pair."""


class TargetMenuTree(SidebarModelView, TargetTree):
    """A tree of one bus's targets whose row menu lists that target's commands; each tree
    supplies only how a row becomes a menu context."""

    def row_menu_context(self, row: CommsRow):
        raise NotImplementedError

    def menu_title(self, row: CommsRow) -> str:
        return self.row_menu_context(row).title

    def menu_still_current(self, row: CommsRow) -> Callable[[], bool]:
        root = self.row_menu_context(row).observed.root
        return lambda: self.model_state.serves(root)


class SelectsTargets(TargetTree):
    """A tree that keeps a selected set of targets: rows select by pointer and keyboard,
    and the set survives navigation while its rows exist."""

    @property
    @abstractmethod
    def selection_state(self):
        ...

    @abstractmethod
    def selection_for(self, row: CommsRow):
        ...

    def accepts_selection(self) -> bool:
        return True

    @abstractmethod
    def selection_group_key(self, selection):
        ...

    @abstractmethod
    def row_in_group(self, group, selection):
        ...

    def row_for(self, selection):
        group = self.groups.get(self.selection_group_key(selection))
        if group is None or not group.accepts_navigation():
            return None
        return self.row_in_group(group, selection)

    def row_selected(self, row: CommsRow) -> bool:
        return self.selection_for(row) in self.selection_state.selected_targets

    @contextmanager
    def selection_change(self):
        previous = set(self.selection_state.selected_targets)
        try:
            yield
        finally:
            changed = previous.symmetric_difference(self.selection_state.selected_targets)
            for row in self.rows:
                if self.selection_for(row) in changed:
                    row.refresh_paint()

    def remember_row(self, row: CommsRow) -> None:
        """Navigation establishes a range anchor; it is not bulk selection."""
        rows = self.rows
        if self.accepts_selection() and row in rows:
            with self.selection_change():
                state = self.selection_state
                state.selected = self.selection_for(row)
                state.selected_targets = ()

    def pointer_select(self, row: CommsRow, *, control: bool=False, shift: bool=False, menu: bool=False) -> None:
        if not self.accepts_selection():
            return
        rows = self.rows
        if row not in rows:
            return
        selected = self.selection_for(row)
        state = self.selection_state
        current = state.selected_targets
        if menu and selected in current:
            return
        identities = tuple(self.selection_for(item) for item in rows)
        with self.selection_change():
            if shift and state.selected in identities:
                start, end = sorted(
                    (identities.index(state.selected), identities.index(selected))
                )
                span = identities[start : end + 1]
                state.selected_targets = (
                    tuple(dict.fromkeys((*current, *span))) if control else span
                )
            elif control:
                state.selected_targets = (
                    tuple(item for item in current if item != selected)
                    if selected in current
                    else (*current, selected)
                )
                state.selected = selected
            else:
                state.selected = selected
                state.selected_targets = (selected,)

    def apply_selection(self) -> None:
        with self.selection_change():
            state = self.selection_state
            shown = {self.selection_for(row) for row in self.rows}
            state.selected_targets = tuple(
                identity for identity in state.selected_targets if identity in shown
            )


class SearchFollower(SidebarVisibilityObserver):
    @on(events.Mount)
    def on_mount(self) -> None:
        self.watch(
            self.query_ancestor(SideBar), "search", self._apply_search, init=True
        )

    def _apply_search(self, value: str) -> None:
        # The sidebar wrote ``value`` into its filter first (`SideBar.watch_search` runs
        # before watchers); the tree lists through that one owner.
        self.filter = self.query_ancestor(SideBar).filter
        self.sync_searched()
