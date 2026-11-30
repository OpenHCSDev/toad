"""A channel tree scoped to one channel, whatever toolkit draws it."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Mapping

from agent_comms.ui_model.sidebar import ChannelRowModel, SidebarModel


class OneChannelTree:
    """Shows the one channel `channel_name` says, listed or not, while the model has it. The name
    is asked for each time: a thread's own channel takes its thread's new name."""

    @abstractmethod
    def channel_name(self, model: SidebarModel) -> str:
        """The channel's current name."""

    def shown_channels(self, model: SidebarModel) -> Mapping[str, ChannelRowModel]:
        rows = model.channels.rows
        if not rows:
            return {}
        name = self.channel_name(model)
        return {name: rows[name]} if name in rows else {}


class ConversationChannel(OneChannelTree):
    """The channel a conversation is in, under its composer."""

    def channel_name(self, model: SidebarModel) -> str:
        return self.conversation.destination(model.observation.thread_names()).name


class OwnChannel(OneChannelTree):
    """A thread's own channel, in the thread's bar: the thread and its subagents."""

    def channel_name(self, model: SidebarModel) -> str:
        return self.branch_source.channel_name(model.observation.thread_names())
