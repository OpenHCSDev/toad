"""Textual-facing: a channel's own stopped filter changes what that channel lists and nothing
else: the global filter is every channel's default, a channel's layer overrides it, and Core
lists every thread some channel still shows."""

from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_status import StoppedThreadStatus
from agent_comms.registry.threads import NativeThread

from toad.settings_schema import SETTINGS
from toad.widgets.comms_sidebar import CommsSidebar


async def test_a_channels_own_filter_changes_only_its_listing(workspace):
    comms = workspace.comms
    for tag in ('alpha', 'beta'):
        comms.channels.create_tag(tag)
    comms.registry.register(NativeThread('sleeper', frozenset({'alpha', 'beta'}), Checkout(workspace.project)),
                            StoppedThreadStatus())
    workspace.thread('awake', 'alpha', 'beta', running=True)
    async with workspace.app(size=(120, 45)) as ui:
        app, _ = ui.textual
        sidebar = app.screen.query_one(CommsSidebar)

        def listed(channel: str) -> set[str]:
            group = sidebar.groups.get(channel)
            return set() if group is None else set(group.member_keys)

        await ui.until(lambda: {'sleeper', 'awake'} <= listed('#alpha') and {'sleeper', 'awake'} <= listed('#beta'),
                       why='both channels list the stopped thread by the global default')

        # The alpha channel hides stopped threads; beta keeps the global default.
        alpha = app.channel_settings('#alpha')
        alpha.field('sidebar.show_stopped').edit(False)
        await ui.until(lambda: 'sleeper' not in listed('#alpha'), why="alpha's own filter")
        assert 'awake' in listed('#alpha')
        assert {'sleeper', 'awake'} <= listed('#beta')
        assert app.coordination_access.sidebar_interest.show_stopped

        # Globally hidden, shown again in beta alone: Core still lists it for beta.
        app.saved_settings.set(SETTINGS.sidebar.show_stopped, False)
        beta = app.channel_settings('#beta')
        beta.field('sidebar.show_stopped').edit(True)
        await ui.until(lambda: 'sleeper' in listed('#beta'), why="beta's own filter over the global one")
        assert 'sleeper' not in listed('#alpha')
        assert app.coordination_access.sidebar_interest.show_stopped

        # Reset gives alpha the global value back; Core keeps observing stopped threads so
        # toggling filters stays client-side without a Core round-trip.
        alpha.field('sidebar.show_stopped').reset()
        assert alpha.source_text('sidebar.show_stopped') == 'Inherited from Global'
        beta.field('sidebar.show_stopped').reset()
        await ui.until(lambda: 'sleeper' not in listed('#beta'), why='beta follows the global filter again')
        assert app.coordination_access.sidebar_interest.show_stopped
