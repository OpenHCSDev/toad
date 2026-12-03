"""A channel tab whose channel is absent from a bus fails restore as TabTargetGone and paints
quietly as gone/unobserved if a cut drops it before retirement closes the tab."""

import pytest

from agent_comms.messaging.channel_targets import ChannelTarget
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.threads import ExternalThread
from agent_comms.transport.tools.sidebar import CommsRetiredViewsTool
from agent_comms.ui_model.sidebar import SidebarModel
from agent_comms.ui_model.unread import ExactUnread, UnobservedUnread
from toad.client.conversation import ChannelConversation, PersonalConversation
from toad.client.history_entry import HistorySessionEntry
from toad.client.tab_identity import TabTargetGone
from toad.client.tab_identity.kinds import CommsTab


class _DirectCore:
    def __init__(self, comms):
        self._comms = comms

    def call(self, request):
        if isinstance(request, CommsRetiredViewsTool):
            return self._comms.views.retired_views(request.threads, request.channels)
        raise AssertionError(f"Unexpected tool request: {request!r}")


class _ObservedBus:
    def __init__(self, comms):
        self.root = comms.root
        self.core = _DirectCore(comms)
        self._comms = comms

    def observes(self, root: str) -> bool:
        return str(self.root) == str(root)

    def user_identity(self, project: Checkout):
        return self._comms.messaging.user_identity(project)


def test_channel_tab_label_and_unread_survive_retired_channel_cut(workspace):
    comms = workspace.comms
    comms.channels.create_tag("thesis")
    conversation = ChannelConversation(ChannelTarget("#thesis"))
    model = SidebarModel(lambda flush: None)

    present = comms.views.viewer_snapshot(Checkout(workspace.project))
    model.apply(present, SidebarModel.derive(present))
    assert conversation.label(present.references) == "#thesis"
    assert conversation.unread(model.observation) == ExactUnread(0)

    comms.channels.delete_tag("thesis")
    absent = comms.views.viewer_snapshot(Checkout(workspace.project))
    model.apply(absent, SidebarModel.derive(absent))
    assert conversation.label(absent.references) == "#thesis (gone)"
    assert conversation.unread(model.observation) == UnobservedUnread()


def test_reopened_comms_tab_raises_tab_target_gone_for_absent_channel_and_deleted_personal_owner(workspace):
    comms = workspace.comms
    project = Checkout(workspace.project)
    observed = _ObservedBus(comms)

    # Channel that does not exist on this bus (e.g. saved from another bus at the same root path).
    missing_channel = CommsTab(ChannelConversation(ChannelTarget("#thesis")), str(comms.root))
    with pytest.raises(TabTargetGone):
        HistorySessionEntry.reopened(missing_channel, observed, project)

    # Present channel reopens cleanly.
    comms.channels.create_tag("thesis")
    opened = HistorySessionEntry.reopened(missing_channel, observed, project)
    assert opened.key.conversation == ChannelConversation(ChannelTarget("#thesis"))

    # Personal channel follows a rename and retires when its owner is deleted.
    owner = ExternalThread("owner", frozenset(), project)
    comms.registry.declare(owner)
    personal_tab = CommsTab(PersonalConversation(owner.incarnation), str(comms.root))
    comms.registry.rename("owner", "renamed")
    opened_personal = HistorySessionEntry.reopened(personal_tab, observed, project)
    assert opened_personal.participants == (owner.incarnation,)

    comms.registry.remove("renamed")
    with pytest.raises(TabTargetGone):
        HistorySessionEntry.reopened(personal_tab, observed, project)
