"""Textual-facing: the channel row's context menu (a modal screen opened by a right click) toggles member activity."""

from agent_comms.cli_verbs.channel_activity import ChannelActivityCliCommand
from agent_comms.projects.checkouts import Checkout
from agent_comms.ui_model.unread import ExactUnread
from support.textual_steps import channel_roster


ACTION = f"/{ChannelActivityCliCommand.declared_name}"


def bodies(comms):
    return [message.body for message in comms.views.channel_display_page("#team").messages]


async def open_menu(ui, sidebar, channel):
    from toad.widgets.comms_sidebar import ChannelGroup

    _, pilot = ui.textual
    group = next(row for row in sidebar.query(ChannelGroup) if row.row.target_name == channel)
    await pilot.click(group.row, button=3)
    return await ui.command_menu(f"the menu of {channel}")


async def test_channel_menu_toggles_member_activity_and_keeps_unpainted_traffic_unread(workspace):
    from toad.widgets.comms_sidebar import CommsSidebar

    workspace.thread("alice", "team")
    workspace.thread("bob", "other")
    comms = workspace.comms
    comms.messaging.send("alice", "#team", "exact route")
    comms.messaging.send("alice", "bob", "outbound from member")
    comms.messaging.send("bob", "alice", "inbound to member")
    comms.messaging.send("bob", "#other", "unrelated route")
    assert bodies(comms) == ["exact route"]

    async with workspace.app(size=(100, 30)) as ui:
        app, _ = ui.textual
        owner = ui.selected_tab
        sidebar = await channel_roster(ui, "#team")
        assert ACTION in await open_menu(ui, sidebar, "#team")
        await ui.choose_menu_command(ACTION)
        await ui.until(lambda: comms.bus.require_channel("#team").any_mode, why="member activity on")
        assert bodies(comms) == ["exact route", "outbound from member", "inbound to member"]
        assert comms.views.viewer_snapshot(Checkout(workspace.project)).channel_unread["#team"] == ExactUnread(count=3)

        await ui.open_channel("#team", actor="alice")
        # The tab switch's toast covers part of the conversation until it fades.
        await ui.until(lambda: all(ui.shows(text) for text in ("inbound to member", "outbound from member", "exact route")),
                       why="every member message on screen")
        await ui.select_tab(owner)
        sidebar = app.screen.query_one(CommsSidebar)

        assert ACTION in await open_menu(ui, sidebar, "#team")
        await ui.choose_menu_command(ACTION)
        await ui.until(lambda: not comms.bus.require_channel("#team").any_mode, why="member activity off")
        assert bodies(comms) == ["exact route"]


def cores_label(comms):
    """Core's own label for the toggle the #team row offers now."""
    return ChannelActivityCliCommand(
        name="#team", enabled=not comms.bus.require_channel("#team").any_mode).action_label()


async def test_the_menu_item_carries_cores_label_before_and_after_the_toggle(workspace):
    workspace.thread("alice", "team")
    comms = workspace.comms
    comms.messaging.send("alice", "#team", "exact route")
    async with workspace.app(size=(100, 30)) as ui:
        sidebar = await channel_roster(ui, "#team")
        before = cores_label(comms)
        assert (await open_menu(ui, sidebar, "#team"))[ACTION] == before
        await ui.choose_menu_command(ACTION)
        await ui.until(lambda: comms.bus.require_channel("#team").any_mode, why="member activity on")
        assert cores_label(comms) != before
        sidebar = await channel_roster(ui, "#team")
        assert (await open_menu(ui, sidebar, "#team"))[ACTION] == cores_label(comms)


async def test_the_all_feed_has_no_member_activity_toggle(workspace):
    workspace.thread("alice", "team")
    async with workspace.app(size=(100, 30)) as ui:
        sidebar = await channel_roster(ui, "#team")
        assert ACTION not in await open_menu(ui, sidebar, "#any")
        await ui.press("escape")
