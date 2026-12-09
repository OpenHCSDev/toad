"""The active bar under a channel's composer: the All bar's channel tree, showing only this
channel, as Qt's `ChannelActivitySidebar` reuses its `ChannelTreeSidebar`."""

from __future__ import annotations

from textual import on
from textual.widget import Widget
from textual.widgets import Input

from toad.client.branch_source import BranchSource
from toad.client.branch_view import BranchView
from toad.client.channel_scope import ConversationChannel, OneChannelTree, OwnChannel
from toad.client.conversation import ConversationKind
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_filter import MemberSearchField, SidebarFilter
from toad.client.sidebar_lines import OpensCollapsed
from toad.native_style import AutoHeight
from toad.sidebar_changes import AllSidebarRows
from toad.widgets.comms_sidebar import ChannelHeaderRow, ChannelTree
from toad.widgets.sidebar_chrome import SidebarSearch


class ClosedChannelHeaderRow(OpensCollapsed, ChannelHeaderRow):
    """A channel's header in a bar: one compact row until opened."""


class SelectedChannelHeaderRow(ClosedChannelHeaderRow):
    """The selected channel's header in its own bar: opening it shows its members instead of
    reopening the tab already open."""

    def open_selected(self) -> None:
        self.header_group.toggle_members()


class MemberSearch(MemberSearchField, SidebarSearch):
    """The search over a bar's channel tree."""

    def __init__(self, searched: BarChannelTree) -> None:
        super().__init__(placeholder=self.search_placeholder)
        self.searched = searched
        self.follow_channel()

    @on(Input.Changed)
    def narrow(self, event: Input.Changed) -> None:
        event.stop()
        self.searched.filter.text = event.value

    @property
    def channel_open(self) -> bool:
        return any(group.expanded for group in self.searched.groups.values())

    def show_field(self, shown: bool) -> None:
        self.set_display_constraint("closed", shown)


class BarChannelTree(OneChannelTree, ChannelTree):
    """A bar's channel tree: its own expansion, selection and search. The All bar's are the app's,
    and selecting in one tree prunes the selection to that tree's rows."""

    def __init__(self, **kwargs) -> None:
        self.activity_state = SidebarState()
        self.filter = SidebarFilter()
        self.filter.subscribe(lambda _text: self.sync_searched())
        super().__init__(**kwargs)
        self.search = MemberSearch(self)

    @property
    def sidebar_state(self) -> SidebarState:
        return self.activity_state

    def leading_rows(self) -> tuple[Widget, ...]:
        return (self.search,)

    def group_toggled(self) -> None:
        self.search.follow_channel()


class ChannelActivity(ConversationChannel, BarChannelTree):
    header_row = SelectedChannelHeaderRow
    DEFAULT_CSS = """
    ChannelActivity {
        height: auto;
        max-height: 33vh;
        overflow-y: auto;
    }
    """

    def __init__(self, view):
        self.view = view
        super().__init__()

    @property
    def conversation(self) -> ConversationKind:
        return self.view.conversation

    def accepts_observation(self) -> bool:
        return self.view.is_current_session and self.model_state.serves(self.view._bound_root)


class ThreadChannel(AutoHeight, OwnChannel, BarChannelTree):
    """A thread's own channel in the thread's bar: the All bar's tree, showing only it."""

    header_row = ClosedChannelHeaderRow

    def __init__(self, strip: BranchView):
        self.strip = strip
        super().__init__()

    @property
    def branch_source(self) -> BranchSource:
        return self.strip.branch_source

    def accepts_observation(self) -> bool:
        return self.strip.on_screen

    def scope_changed(self) -> None:
        """The bar follows a thread now, or the thread took a new name: show its channel."""
        shown = self.model_state.current_model()
        if shown is not None and set(self.groups) != set(self.shown_channels(shown)):
            self.present(change=AllSidebarRows(), reorder=True)
