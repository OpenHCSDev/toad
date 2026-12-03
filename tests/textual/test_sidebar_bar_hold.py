"""Textual-facing: a press held a second on the channels sidebar reveals its size slider and
placement actions; a shorter press, or one that moves, leaves them hidden."""

import asyncio

from textual import events

from toad.widgets.channels_sidebar import ChannelsSidebar


async def test_a_held_press_on_the_sidebar_reveals_its_controls_and_a_short_or_moved_one_does_not(workspace):
    workspace.thread('holder', 'holding')
    async with workspace.app(size=(120, 40)) as ui:
        app, pilot = ui.textual
        sidebar = app.screen.query_one(ChannelsSidebar)
        await ui.until(lambda: sidebar.panels_loaded, why='the channels sidebar')
        controls = sidebar.layout_controls
        # A blank line of the bar below its listing, in screen cells.
        spot = (sidebar.region.x + 2, sidebar.region.bottom - 6)
        moved = (spot[0] + 6, spot[1])
        assert not controls.display, 'the controls show before any hold'

        assert await pilot.mouse_down(offset=spot)
        await asyncio.sleep(0.4)
        await pilot.mouse_up(offset=spot)
        await asyncio.sleep(0.9)
        assert not controls.display, 'a 0.4 s press revealed the controls'

        assert await pilot.mouse_down(offset=spot)
        await asyncio.sleep(0.3)
        # A terminal reports each move with its distance from the last one; the pilot's own
        # hover reports none, so the move is posted as the driver posts it.
        app.post_message(events.MouseMove(None, moved[0], moved[1], moved[0] - spot[0], 0, 1,
                                          False, False, False, screen_x=moved[0], screen_y=moved[1]))
        await pilot.pause()
        await asyncio.sleep(1.0)
        await pilot.mouse_up(offset=moved)
        assert not controls.display, 'a press that moved revealed the controls'

        assert await pilot.mouse_down(offset=spot)
        await asyncio.sleep(1.3)
        await pilot.mouse_up(offset=spot)
        await ui.until(lambda: controls.display, why='a 1.3 s hold reveals the controls')
        assert not sidebar.collapsed, 'the hold also folded the sidebar'
