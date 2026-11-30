"""The active bar under a channel's composer: the All bar's channel tree, showing only this
channel, as Qt's `ChannelActivitySidebar` reuses its `ChannelTreeSidebar`."""

from collections.abc import Mapping

from agent_comms.ui_model.sidebar import ChannelRowModel, SidebarModel

from toad.client.session_tracker import SidebarState
from toad.widgets.comms_sidebar import ChannelHeaderRow, ChannelTree


class SelectedChannelHeaderRow(ChannelHeaderRow):
    """The selected channel's header in its active bar: one compact row until opened, and
    opening it shows its members instead of reopening the tab already open."""

    def opens_expanded(self) -> bool:
        return False

    def open_selected(self) -> None:
        self.header_group.toggle_members()


class ChannelActivity(ChannelTree):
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

    def shown_channels(self, model: SidebarModel) -> Mapping[str, ChannelRowModel]:
        name = self.view.conversation.target.name
        channel = model.channels.rows.get(name)
        return {} if channel is None else {name: channel}

    def accepts_observation(self) -> bool:
        return self.view.is_current_session and self.model_state.serves(self.view._bound_root)
