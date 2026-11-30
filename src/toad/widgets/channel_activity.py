"""The active bar under a channel's composer: the All bar's channel tree, showing only this
channel, as Qt's `ChannelActivitySidebar` reuses its `ChannelTreeSidebar`."""

from toad.client.branch_source import BranchSource
from toad.client.branch_view import BranchView
from toad.client.channel_scope import ConversationChannel, OwnChannel
from toad.client.conversation import ConversationKind
from toad.client.session_tracker import SidebarState
from toad.native_style import AutoHeight
from toad.sidebar_changes import AllSidebarRows
from toad.widgets.comms_sidebar import ChannelHeaderRow, ChannelTree


class SelectedChannelHeaderRow(ChannelHeaderRow):
    """The selected channel's header in its active bar: one compact row until opened, and
    opening it shows its members instead of reopening the tab already open."""

    def opens_expanded(self) -> bool:
        return False

    def open_selected(self) -> None:
        self.header_group.toggle_members()


class ChannelActivity(ConversationChannel, ChannelTree):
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
        # Its own expansion and selection: the All bar's are the app's, and selecting in
        # one tree prunes the selection to that tree's rows.
        self.activity_state = SidebarState()
        super().__init__()

    @property
    def sidebar_state(self) -> SidebarState:
        return self.activity_state

    @property
    def conversation(self) -> ConversationKind:
        return self.view.conversation

    def accepts_observation(self) -> bool:
        return self.view.is_current_session and self.model_state.serves(self.view._bound_root)


class ClosedChannelHeaderRow(ChannelHeaderRow):
    """A channel's header in a thread's bar: one compact row until opened."""

    def opens_expanded(self) -> bool:
        return False


class ThreadChannel(AutoHeight, OwnChannel, ChannelTree):
    """A thread's own channel in the thread's bar: the All bar's tree, showing only it."""

    header_row = ClosedChannelHeaderRow

    def __init__(self, strip: BranchView):
        self.strip = strip
        self.activity_state = SidebarState()
        super().__init__()

    @property
    def sidebar_state(self) -> SidebarState:
        return self.activity_state

    @property
    def branch_source(self) -> BranchSource:
        return self.strip.branch_source

    def accepts_observation(self) -> bool:
        return self.strip.on_screen

    def scope_changed(self) -> None:
        """The bar follows a thread now, or the thread took a new name: show its channel."""
        if self.model_state.shows_model() and set(self.groups) != set(self.shown_channels(self.model_state.shown)):
            self.present(change=AllSidebarRows(), reorder=True)
