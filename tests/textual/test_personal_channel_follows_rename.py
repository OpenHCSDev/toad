"""A thread's own channel tab is its owner's, through a rename: one tab, the current name, the unread of the
whole history, and posts that land in the renamed channel."""

import asyncio

from python_introspect.nominal.field_codec import FieldCodec

from toad.client.conversation import ConversationKind, PersonalConversation
from toad.navigation_context import NavigationContext
from toad.navigation_target import PersonalTarget
from toad.widgets.comms_chat import CommsChatView


async def until(condition, why):
    for _ in range(80):
        if condition():
            return
        await asyncio.sleep(0.1)
    raise AssertionError(why)


async def test_the_tab_follows_its_owners_rename(workspace):
    workspace.thread("owner", "team")
    workspace.comms.messaging.send("owner", "##owner", "before the rename")
    viewer = workspace.viewer
    async with workspace.app(size=(110, 35)) as ui:
        app, _ = ui.textual
        context = NavigationContext(app, ui.selected_tab, app.project_dir, viewer)
        first = await PersonalTarget("##owner").open(context)
        screen = app.selected_session
        await screen.wait_content_ready()
        conversation = screen.query_one(CommsChatView).conversation
        assert type(conversation) is PersonalConversation
        assert FieldCodec.decode(ConversationKind, FieldCodec.encode(conversation)) == conversation

        workspace.comms.registry.rename("owner", "renamed")
        await until(lambda: screen.navigation_target.name == "##renamed", "the tab names the renamed channel")
        observed = app.coordination_access.observation.observed
        await until(lambda: "owner" not in observed().sidebar.threads.rows, "the observation holds the rename")
        snapshot = observed().sidebar.observation.require_snapshot()
        assert conversation.label(snapshot.references) == "##renamed"
        assert conversation.unread(observed().sidebar.observation) == (
            observed().sidebar.observation.channel_unread("##renamed"))
        assert not await asyncio.to_thread(conversation.read_only, observed().core), "its composer still posts"
        assert await PersonalTarget("##renamed").open(context) == first, "the same tab, not a second one"
        assert not ui.reported_errors()
