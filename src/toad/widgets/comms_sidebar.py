"""Agent-comms channels and remote sessions for Toad's session panel.

IRC semantics for fully-detailed agent threads:

- **Click** a thread row -> opens its DM as a native Toad session.
- **Click** a channel row -> opens that channel as a native Toad session.
- **Right-click** -> context menu: fork, stop, acknowledge, copy name.
- Compact live rows: name, unread badge, and authoritative thread activity.

View, not authority: renders Core's sidebar presentation model
(``agent_comms.ui_model.sidebar``) and acts through ``agent_comms`` operations.
"""

from __future__ import annotations

from collections.abc import Collection

from abc import abstractmethod

from agent_comms.messaging.display_order import ThreadSort
from agent_comms.ui_model.sidebar import ChannelRowModel, SidebarModel, ThreadRowModel
from toad.sidebar_rows import (
    AGELESS,
    ChannelLineText,
    ChannelRowFace,
    RowAge,
    ThreadLineText,
    ThreadRowFace,
)
from toad.client.sidebar_filter import SearchedChannels
from textual.content import Content
from toad.client.sort_control import ChannelMemberOrder
from textual.geometry import Region
from textual.widget import Widget
from ui_theme.effects import NEW_MESSAGE


from metaclass_registry.mro_dispatch import handles
from toad.core.events import SessionChangedEvent, ThreadIdentityChanged
from toad.navigation_target import (
    KnownThreadTarget,
    ThreadTarget,
    channel_target,
)
from toad.client.session_tracker import SidebarSelection, SidebarState
from toad.widgets.selection import HoverActionStatic
from toad.client.application_actions import NewSessionControl
from toad.widget_actions import OpensSelected
from toad.client.sort_control import ThreadSortForm
from toad.widgets.session_sort import ChannelListSort, SortChoice
from toad.widgets.sidebar_tree import ActiveSegment, DetailedRow, GroupHeaderLine, HeaderSegment, PointerDetailedRow, SelectsTargets, SidebarGroup, SearchFollower, TargetTreeMember
from toad.widgets.side_bar import SideBar, SideBarCollapsible
from textual import on
from toad.native_style import (
    AutoHeight,
    FillWidth,
    NoPadding,
)
from textual.events import Mount

from toad.sidebar_contracts import ChannelGroupRows, FindsOpenViews, GroupedSidebar

from toad.widgets.sidebar_tree import ListedRow
from toad.sidebar_changes import SidebarChange
from toad.client.line_blocks import MutedRole
from toad.client.sidebar_models import UnpaintedChannel
from collections.abc import Callable
from toad.sidebar_model_view import SidebarModelView
import asyncio
from dataclasses import replace
from toad.sidebar_contracts import NavigationRefresh
from agent_comms.messaging.channel_targets import (
    CommandTarget,
    OneChannel,
    PerTargetChannels,
)
from toad.constants import ALL_COMMS_TARGET



class SidebarNavigation(NavigationRefresh):
    def __init__(self, sidebar):
        self.sidebar = sidebar
        self.ready = asyncio.Event()
        self.revision = 0

    @property
    def state(self) -> SidebarState:
        return self.sidebar.sidebar_state

    @property
    def restoring(self) -> bool:
        return not self.ready.is_set()

    def reset(self) -> None:
        self.ready.clear()

    def capture(self) -> None:
        if not self.restoring:
            self.state.panel_scroll_y = self.sidebar.scroll_container.scroll_y

    async def prepare(self) -> None:
        self.revision += 1
        revision = self.revision
        self.ready.clear()
        # Retained rows belong to their validated route. Hide a changed route
        # before its first frame; ordinary same-route tab switches keep the
        # already-rendered roster while the canonical refresh runs afterward.
        if self.sidebar.enabled and self.sidebar.model_state.current_model() is not None:
            observed = self.sidebar.model_state.observed
            if (await self.sidebar.app.coordination_access.route_changed()
                    and self.revision == revision and self.sidebar.model_state.observes(observed)):
                self.sidebar.display = False

    def start(self) -> None:
        """Rebuild native rows only after the selected shell has been painted."""
        if not self.sidebar.accepts_publication():
            return
        self.sidebar.present()
        self.sidebar.call_after_refresh(self.finish, self.revision)

    def finish(self, revision: int) -> None:
        if revision != self.revision or not self.sidebar.accepts_publication():
            return
        if (self.sidebar.display and self.sidebar.model_state.current_model() is not None
                and not self.ready.is_set()):
            # The native sender barrier owns committed row geometry. Restore
            # this reader through its original scroll owner; a changed position
            # needs that owner's next publication before navigation is ready.
            if self.restore_scroll():
                self.sidebar.call_after_refresh(self.finish, revision)
                return
            self.ready.set()

    def menu_context(self, row: ListedRow):
        context = row.target.menu_context(
            self.sidebar, mode_name=self.sidebar.open_views.get(row.target_name),
            channel=OneChannel(self.sidebar.selection_for(row).channel))
        selected = self.state.selected_targets
        names = tuple(dict.fromkeys(item.target for item in selected))
        if len(selected) < 2:
            return context
        channels = {name: tuple(dict.fromkeys(item.channel for item in selected
                                             if item.target == name))
                    for name in names}
        return replace(context, targets=tuple(CommandTarget.named(name) for name in names),
                       mode=None, channel=PerTargetChannels(channels))

    def apply(self) -> None:
        """Reconcile the canonical selection with visible rows after membership changes."""
        state = self.state
        had_selection = bool(state.selected_targets)
        self.sidebar.apply_selection()
        selected = state.selected
        if selected is not None and self.sidebar.row_for(selected) is None:
            with self.sidebar.selection_change():
                header = SidebarSelection(selected.channel, selected.channel)
                state.selected = header if self.sidebar.row_for(header) is not None else None
                if had_selection and (not state.selected_targets):
                    state.preserve_selected_target()

    def restore_scroll(self) -> bool:
        if self.sidebar.model_state.current_model() is None:
            return False
        if self.restoring and self.sidebar.is_attached and self.sidebar.screen is self.sidebar.app.screen:
            viewport = self.sidebar.scroll_container
            before = viewport.scroll_y
            viewport.scroll_to(y=self.state.panel_scroll_y, animate=False, immediate=True)
            return before != viewport.scroll_y
        return False

    async def focus_current(self) -> None:
        """Focus the current session in this authoritative sessions view."""
        self.sidebar.present()
        rows = self.sidebar.rows
        if not rows:
            return
        current = self.sidebar.current_rows
        if not current:
            group = self.sidebar.groups.get(ALL_COMMS_TARGET)
            if group is not None:
                group.reveal_members()
                rows = self.sidebar.rows
                current = self.sidebar.current_rows
        target = current[0] if current else rows[0]
        self.sidebar.focus_row(target)

class ChannelUnreadSegment(HeaderSegment):
    """The channel's unread count, beside its title; a click opens the channel like the title."""

    def content(self, group: ChannelGroup) -> Content:
        return Content.styled(
            group.row.badge_stretch(group.row.line_text.badge),
            group.row.app.colours.style(MutedRole),
        )


class ChannelSortSegment(ActiveSegment):
    """The channel's member order; a click opens its menu under this stretch."""

    def content(self, group: ChannelGroup) -> Content:
        return Content.styled(
            group.row.control_stretch(group.sort_choice.sort_label),
            group.row.app.colours.style(MutedRole),
        )

    async def activate(self, row: GroupHeaderLine) -> None:
        await row.header_group.sort_choice.open_sort()


CHANNEL_SORT = ChannelSortSegment()


class ChannelSortChoice(ChannelMemberOrder, SortChoice[ThreadSort]):
    """A channel's member order, presented by its header line's order stretch."""

    def __init__(self, row: ChannelHeaderRow):
        self.row = row
        super().__init__(ThreadSortForm, row.target_name)

    @property
    def sort_host(self) -> Widget:
        return self.row

    @property
    def sort_anchor(self) -> Region:
        return self.row.segment_region(CHANNEL_SORT)

    def sort_changed(self) -> None:
        if self.row.is_mounted:
            self.row.refresh(layout=False)

    async def order_writer(self):
        return self.write_order



class ChannelGroup(ChannelGroupRows, SidebarGroup["ThreadRow"]):
    """A view of one channel row of the sidebar model and the thread rows it lists."""
    trailing_segments = (ChannelUnreadSegment(), CHANNEL_SORT)
    sidebar: ChannelTree

    def header_navigation_rows(self) -> tuple:
        return (self.row,)

    def header_rows_for_target(self, target: str) -> tuple:
        return (self.row,) if self.row.target_name == target else ()

    def __init__(self, sidebar: ChannelTree, row: ChannelHeaderRow, *, expanded: bool):
        self.sidebar = sidebar
        self.channel: ChannelRowModel = UnpaintedChannel(row.target_name)
        self.sort_choice = ChannelSortChoice(row)
        super().__init__(row, expanded=expanded)

    @property
    def unread_counts(self):
        return self.app.settings.sidebar.unread_counts

    def header_presented(self, previous: ChannelRowModel, channel: ChannelRowModel) -> None:
        row = self.row
        if row.is_mounted and (previous.active != channel.active or previous.unread != channel.unread):
            row.run_effect(NEW_MESSAGE)
        if (previous.unread != channel.unread or previous.order is not channel.order
                or previous.summary() != channel.summary()):
            # The badge, the order and the detail line are painted stretches, not layout.
            row.refresh(layout=False)

    def members_toggled(self) -> None:
        """The channel's open state is the sidebar navigation's, kept by name."""
        self.sidebar.sidebar_state.set_expanded(self.row.target_name, self.expanded)
        self.sidebar.group_toggled()

    def reveal_members(self) -> None:
        if not self.expanded:
            self.toggle_members()

    def rows_changed(self) -> None:
        self.sidebar.navigation.apply()

    def new_row(self, name: str) -> ThreadRow:
        return ThreadRow(ThreadTarget(name), name)

    def show_member(self, name: str, view: ThreadRow) -> None:
        """Paint one member row from its current model row."""
        sidebar = self.sidebar
        shown = sidebar.model_state.shown
        channel = self.channel
        view.show(shown.threads.rows[name], pinned=name in channel.pinned_members,
                  age=RowAge.of(sidebar.member_sort_time(shown, channel.name, name)))

    def accepts_members(self) -> bool:
        """Attached groups may outlive the model while their sidebar is hidden."""
        return super().accepts_members() and self.sidebar.model_state.current_model() is not None

    @property
    def member_keys(self):
        shown = self.sidebar.model_state.shown
        name = self.row.target_name
        return self.sidebar.listed_members(shown, name, shown.channels.rows[name])


class ChannelHeaderRow(ChannelRowFace, DetailedRow, GroupHeaderLine, ListedRow):
    """A channel group's header line: disclosure, the channel's name, unread and order,
    over a second line carrying how many of its agents are up and which tags it covers.
    Alternating channel row tones come from the shared `ChannelRowFace.row_tones`."""

    line_text = ChannelLineText("", "", UnpaintedChannel(""), "")

    def show_channel_text(self, text: ChannelLineText) -> None:
        previous, self.line_text = self.line_text, text
        if previous.label != text.label:
            self.set_label(text.label)
        self.tooltip = text.tooltip
        self.follow_activity(text.channel.active)

    def detail(self) -> str:
        return self.line_text.channel.summary(self.wave_phase())

    def repaint_wave(self) -> None:
        """The spinner under the name turns with the wave, so the whole header renders again."""
        self.refresh(layout=False)

    def header_lines(self, line: Content) -> Content:
        return self.with_detail(line)


class ThreadStatusRow(
    ThreadRowFace,
    PointerDetailedRow,
    ListedRow,
):
    """Thread rows draw the thread name in primary foreground and the state summary muted."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.thread_row: ThreadRowModel | None = None
        self.pinned = False
        self.action_status: str = ""
        self.age_text: str = ""

    @property
    def busy(self) -> bool:
        return self.thread_row is not None and self.line_text is not None and self.line_text.busy

    line_text: ThreadLineText | None = None

    def detail(self) -> str:
        """The shared line text's second row (ThreadRowFace); none before the first paint."""
        if self.thread_row is None or self.line_text is None:
            return ""
        return self.line_text.detail

    def show(self, row: ThreadRowModel, *, pinned: bool = False, age: RowAge = AGELESS) -> None:
        """Render the model with this app's pin and pending action, after its age in the list."""
        app = self.app
        row = app.session_navigation.thread_row(row)
        action_status = app.thread_actions.pending.get(row.name, "")
        # The age's wording, not its instant: a row repaints when "1h" becomes "2h".
        shown = (row, pinned, action_status, age.before(""))
        if shown == (self.thread_row, self.pinned, self.action_status, self.age_text):
            return
        previous = self.thread_row
        self.thread_row, self.pinned, self.action_status, self.age_text = shown
        # The drawn row knows the thread's birth: opening it asks Core nothing first.
        self.target = KnownThreadTarget(row.name, row.incarnation)
        self.present_thread(row, pinned=pinned, action_status=action_status,
                            counts=app.settings.sidebar.unread_counts, age=age)
        if self.is_mounted and previous is not None and (
                previous.status.is_working() != row.status.is_working() or previous.unread != row.unread):
            self.run_effect(NEW_MESSAGE)

    def show_thread_text(self, text: ThreadLineText) -> None:
        self.line_text = text
        self.tooltip = Content(text.tooltip)
        title = self.activity_content(Content(text.name), text.busy, prefix=Content(text.prefix))
        self.update(self.with_detail(title), layout=False)

    def set_label(self, label: str) -> None:
        self.retire_thread_row()
        super().set_label(label)

    def retire_thread_row(self) -> None:
        self.stop_effect()
        self.thread_row = None
        self.line_text = None

    def repaint_wave(self) -> None:
        """The name wave paints only this two-row view's label line."""
        self.repaint_region(Region(0, 0, self.size.width, 1))


class ThreadRow(ThreadStatusRow):
    """A retained wire thread row, with an optional currently open native view."""


class NewSessionButton(
    NewSessionControl,
    FillWidth,
    NoPadding,
    TargetTreeMember,
    HoverActionStatic,
):
    """Create another agent session for the current project."""


    can_focus = True

    def __init__(self) -> None:
        super().__init__(self.label)

    @property
    def primary_activation(self):
        return self.create

    async def create(self) -> None:
        await self.start_session(self.app)

class ChannelTree(
    SearchedChannels,
    SidebarModelView,
    SelectsTargets,
    FindsOpenViews,
    GroupedSidebar,
    OpensSelected,
):
    """Channel groups and their threads over the observed service's sidebar model.

    It mounts or removes groups and rows only for added and removed keys,
    repaints only changed rows and reorders on a changed order. Which channels it
    shows is `shown_channels`: the All bar shows every one, the active bar under a
    channel's composer only that channel (`ChannelActivity`), as Qt's
    `ChannelTreeSidebar` does. Which tab has a thread open and pending thread actions
    are this view's own UI state.
    """

    GROUP_MOUNT = "sidebar-groups"
    # The header each channel group draws.
    header_row: type[ChannelHeaderRow] = ChannelHeaderRow

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.can_focus = True
        self.navigation = SidebarNavigation(self)
        self.groups: dict[str, ChannelGroup] = {}
        # Creates and mounts the model's channel groups this view lacks.
        self._group_mounting = None
        # Thread name -> the mode of the tab that has it open.
        self.open_views: dict[str, str] = {}

    @property
    @abstractmethod
    def sidebar_state(self) -> SidebarState:
        """Expansion and selection this tree keeps across its rows' lifetimes."""

    def leading_rows(self) -> tuple[Widget, ...]:
        """Rows drawn before the channel groups."""
        return ()

    def channel_thread_sort(self, name: str):
        return self.app.channel_thread_sort(name)

    def keeps_group(self, group: ChannelGroup, matching_keys: Collection) -> bool:
        return self.keeps_channel(group.row.target_name, matching_keys)

    def group_toggled(self) -> None:
        """The reader opened or closed a channel."""

    def channels_synced(self, model: SidebarModel) -> None:
        """What this tree does of its own once a change has reached its groups."""

    def accepts_publication(self) -> bool:
        """The mounted widget owns the legality of writing its presentation."""
        return (self.is_attached and not self.is_leaving
                and self.app.is_running and self.screen.is_current)

    def row_menu_context(self, row: ListedRow):
        return self.navigation.menu_context(row)

    def stop_mounting(self) -> None:
        self.workers.cancel_group(self, self.GROUP_MOUNT)
        self._group_mounting = None

    def model_replaced(self) -> None:
        self.stop_mounting()
        self.display = False
        self.navigation.reset()
        if self.groups:
            self.remove_children(list(self.groups.values()))
            self.groups.clear()

    def sync(self, *, change: SidebarChange, reorder: bool = False) -> None:
        """Apply the changed rows without rebuilding other groups' members."""
        model = self.model_state.shown
        rows = self.shown_channels(model)
        unmounted = tuple(row for row in self.leading_rows() if not row.is_attached)
        if unmounted:
            self.mount(*unmounted)
        removed = [key for key in self.groups if key not in rows]
        if removed:
            self.remove_children([self.groups.pop(key) for key in removed])
        added = any(key not in self.groups for key in rows)
        change.apply_comms(self, rows)
        if self._group_mounting is None or self._group_mounting.is_finished:
            if added:
                self._group_mounting = self.run_worker(self._mount_groups(), group=self.GROUP_MOUNT)
            elif removed or reorder:
                self.order_groups()
        self.channels_synced(model)
        change.apply_navigation(self)
        self.display = True

    async def _mount_groups(self) -> None:
        """Create and mount the model's channel groups this view lacks, one at a time, in model order.

        Each group builds its header and member rows in loop turns of its
        own; built together, every group would be built in the same turn.
        The mounted groups are ordered once per pass, not after each mount.
        """
        while self.is_attached:
            missing = [key for key in self.shown_channels(self.model_state.shown) if key not in self.groups]
            if not missing:
                self.order_groups()
                return
            for key in missing:
                rows = self.shown_channels(self.model_state.shown)
                if key not in rows or key in self.groups or not self.is_attached:
                    continue  # Removed or mounted while the previous group mounted.
                row = self.header_row(channel_target(key), key)
                group = self.groups[key] = ChannelGroup(self, row, expanded=self.sidebar_state.is_expanded(
                    key, row.opens_expanded()))
                group.present(rows[key])  # Its members sync once it is mounted.
                await self.mount(group)

    @property
    def member_keys(self):
        shown = self.model_state.shown
        return (key for name, channel in self.shown_channels(shown).items()
                for key in self.listed_members(shown, name, channel))

    def order_groups(self) -> None:
        """Order the groups admitted by sync; removed channels retire before member work."""
        groups = tuple(self.groups[key] for key in self.shown_channels(self.model_state.shown) if key in self.groups)
        for index, group in enumerate(groups):
            group.row.place(index)
        ordered = (*self.leading_rows(), *groups)
        live = tuple(child for child in self.children if not child.is_leaving)
        if live != ordered:
            positions = {widget: index for index, widget in enumerate(ordered)}
            self.sort_children(key=lambda child: positions.get(child, len(positions)))
        self.navigation.apply()

    @on(Mount)
    def on_mount(self) -> None:
        self.subscribe_core(self.app.session_tracker.events)

    @handles(SessionChangedEvent, ThreadIdentityChanged)
    async def session_changed(self, event: SessionChangedEvent | ThreadIdentityChanged) -> None:
        self.open_views = self.find_open_views()

    @property
    def navigation_groups(self):
        return (group for key in self.shown_channels(self.model_state.shown)
                if (group := self.groups.get(key)) is not None and not group.is_leaving)

    @property
    def selection_state(self):
        return self.sidebar_state

    def selection_for(self, row):
        return SidebarSelection(row.query_ancestor(ChannelGroup).row.target_name, row.target_name)

    def selection_group_key(self, selection):
        return selection.channel

    def row_in_group(self, group, selection):
        if selection.target == selection.channel:
            return group.row
        return group.rows.get(selection.target) if group.members_visible else None

    def menu_title(self, row: ListedRow) -> str:
        return self.row_menu_context(row).title

    def menu_still_current(self, row: ListedRow) -> Callable[[], bool]:
        root = self.row_menu_context(row).observed.root
        return lambda: self.model_state.serves(root)


class CommsSidebar(AutoHeight, SearchFollower, ChannelTree):
    """The All bar: every channel the observed service lists, under New Session, its
    selection and expansion the app's, its scroll restored with its sidebar's."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.padding = (0, 0, 1, 0)

    def __init__(self, *, observe: bool = True, **kwargs):
        super().__init__(**kwargs)
        self.enabled = observe
        self.new_session = NewSessionButton()

    @property
    def sidebar_state(self) -> SidebarState:
        return self.app.sidebar_state

    def leading_rows(self) -> tuple[Widget, ...]:
        return (self.new_session,)

    def accepts_observation(self) -> bool:
        return (self.enabled and self.accepts_publication()
                and not self.query_ancestor(SideBar).collapsed)

    def accepts_selection(self) -> bool:
        return not self.navigation.restoring

    @on(Mount)
    async def on_mount(self) -> None:
        await self.navigation.prepare()
        self.screen.start_sidebar_navigation(self)

    def bind_observation(self, observed) -> None:
        if not self.screen.belongs_to_wire(observed.root):
            self.display = False
            return
        super().bind_observation(observed)

    def sidebar_visibility_changed(self) -> None:
        self.stop_mounting()
        super().sidebar_visibility_changed()

    def set_enabled(self, enabled: bool) -> None:
        self.enabled = enabled
        self.present()

    def channels_synced(self, model: SidebarModel) -> None:
        control = self.query_ancestor(SideBarCollapsible).header_control
        assert isinstance(control, ChannelListSort)
        control.update_order(model.observation.channel_order())
        if not self.navigation.ready.is_set() and self.screen.is_current:
            self.call_after_refresh(self.navigation.finish, self.navigation.revision)
