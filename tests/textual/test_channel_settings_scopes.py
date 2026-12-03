"""Textual-facing: a channel's list settings follow Global, then the project, then the channel.
What a channel lists (its disconnected threads) and in what order (its thread sort) take the
nearest scope that sets them; the channel's menu says where each value comes from, and its reset
gives the channel the inherited value back."""

import json
from pathlib import Path

from agent_comms.display_order import CreatedThreadSort, LastMessageThreadSort
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_creation import RecordedCreationTime
from agent_comms.registry.thread_status import NoBridgeThreadStatus, StoppedThreadStatus
from agent_comms.registry.threads import ExternalThread, NativeThread

from support.textual_steps import channel_roster
from toad.preferences import SETTINGS
from toad.widgets.session_sort import ChannelListSort


def listed(tree, channel: str) -> list[str]:
    group = tree.groups.get(channel)
    return [] if group is None else list(group.member_keys)


async def test_show_disconnected_hides_and_shows_threads_with_no_bridge(workspace):
    comms = workspace.comms
    comms.channels.create_tag('alpha')
    project = Checkout(workspace.project)
    comms.registry.register(ExternalThread('unbridged', frozenset({'alpha'}), project), NoBridgeThreadStatus())
    comms.registry.register(NativeThread('sleeper', frozenset({'alpha'}), project), StoppedThreadStatus())
    workspace.thread('awake', 'alpha', running=True)
    async with workspace.app(size=(120, 45)) as ui:
        app, _ = ui.textual
        tree = await channel_roster(ui, '#alpha')
        await ui.until(lambda: {'unbridged', 'sleeper', 'awake'} <= set(listed(tree, '#alpha')),
                       why='every thread by the defaults')

        app.saved_settings.set(SETTINGS.sidebar.show_disconnected, False)
        await ui.until(lambda: 'unbridged' not in listed(tree, '#alpha'),
                       why='the global filter hides the thread with no bridge')
        assert {'sleeper', 'awake'} <= set(listed(tree, '#alpha')), 'hiding disconnected hid others'

        app.channel_settings('#alpha').field('sidebar.show_disconnected').edit(True)
        await ui.until(lambda: 'unbridged' in listed(tree, '#alpha'),
                       why="the channel's own filter shows it again")

        app.saved_settings.set(SETTINGS.sidebar.show_stopped, False)
        await ui.until(lambda: 'sleeper' not in listed(tree, '#alpha'), why='stopped threads hidden')
        assert 'unbridged' in listed(tree, '#alpha'), 'hiding stopped threads hid the disconnected one'


async def test_a_channels_sort_override_wins_and_its_absence_inherits_the_project_then_global(workspace):
    comms = workspace.comms
    comms.channels.create_tag('alpha')
    project = Checkout(workspace.project)
    # Created newest first reads c, b, a; last message sent reads a, b, c.
    for created, name in enumerate(('a', 'b', 'c'), start=1):
        comms.registry.declare(NativeThread(name, frozenset({'alpha'}), project,
                                            created_at=RecordedCreationTime(float(created))))
    for name in ('c', 'b', 'a'):
        comms.messaging.send(name, '#alpha', f'{name} speaks')
    by_created, by_sent = ['c', 'b', 'a'], ['a', 'b', 'c']
    async with workspace.app(size=(120, 45)) as ui:
        app, _ = ui.textual
        tree = await channel_roster(ui, '#alpha')
        channel = app.channel_settings('#alpha')
        project_layer = app.saved_settings.scope_settings(channel.scope.ancestry()[:2])
        group = tree.groups['#alpha']

        # Each step picks the order the listing does not show yet, so a listing that ignores
        # the settings cannot pass by already being in that order.
        first, flipped = ((LastMessageThreadSort, by_sent) if listed(tree, '#alpha') == by_created
                          else (CreatedThreadSort, by_created))
        unflipped = by_created if flipped == by_sent else by_sent
        other = CreatedThreadSort if first is LastMessageThreadSort else LastMessageThreadSort

        app.saved_settings.set(SETTINGS.sidebar.thread_sort, first)
        await ui.until(lambda: listed(tree, '#alpha') == flipped,
                       why=f'the channel inherits the global sort ({first.title})')
        assert group.sort_choice.order is first

        project_layer.field('sidebar.thread_sort').edit(other)
        await ui.until(lambda: listed(tree, '#alpha') == unflipped,
                       why="the channel inherits the project's sort over the global one")
        assert channel.source_text('sidebar.thread_sort') == f'Inherited from {project_layer.scope.label}'

        channel.field('sidebar.thread_sort').edit(first)
        await ui.until(lambda: listed(tree, '#alpha') == flipped,
                       why="the channel's own sort wins over the project's")
        assert group.sort_choice.order is first


async def test_the_channel_menu_says_where_each_filter_comes_from_and_resets_to_inherited(workspace):
    comms = workspace.comms
    comms.channels.create_tag('alpha')
    comms.registry.register(ExternalThread('unbridged', frozenset({'alpha'}), Checkout(workspace.project)),
                            NoBridgeThreadStatus())
    workspace.thread('awake', 'alpha', running=True)
    async with workspace.app(size=(120, 45)) as ui:
        app, _ = ui.textual
        tree = await channel_roster(ui, '#alpha')
        choice = tree.groups['#alpha'].sort_choice
        channel = app.channel_settings('#alpha')

        def labels() -> list[str]:
            return [label for _run, label in choice.settings_menu_items()]

        def item(start: str):
            return next(run for run, label in choice.settings_menu_items() if label.startswith(start))

        assert '✓ Show disconnected (Inherited from Global)' in labels()
        assert not any(label.startswith('↩') for label in labels()), 'nothing to reset yet'

        item('✓ Show disconnected')()
        await ui.until(lambda: 'unbridged' not in listed(tree, '#alpha'), why="the channel's toggle")
        assert '○ Show disconnected (Override for #alpha)' in labels()
        assert '↩ Reset Show disconnected' in labels()
        saved = Path(channel.path)
        await ui.until(lambda: saved.exists() and 'sidebar.show_disconnected' in json.loads(saved.read_text())['values'],
                       why="the channel's override is saved")

        item('↩ Reset Show disconnected')()
        await ui.until(lambda: 'unbridged' in listed(tree, '#alpha'),
                       why='the reset channel follows the global filter again')
        assert '✓ Show disconnected (Inherited from Global)' in labels()
        assert not any(label.startswith('↩') for label in labels())
        await ui.until(lambda: 'sidebar.show_disconnected' not in json.loads(saved.read_text())['values'],
                       why='the reset is saved')

        # Global is the top of the chain: its menu has nothing to reset to.
        global_menu = app.workspace_chrome.channels.query_one(ChannelListSort)
        global_labels = [label for _run, label in global_menu.settings_menu_items()]
        assert '✓ Show disconnected (Global setting)' in global_labels
        assert not any(label.startswith('↩') for label in global_labels), global_labels
