"""Vim's f and ctrl+f open the left- and right-click hints from a focused workspace widget."""
from textual.widgets._hints import HintLabel, HintSession

from toad.key_modes import VimInsert
from toad.settings_schema import SETTINGS
from toad.widgets.comms_sidebar import CommsSidebar


async def test_f_and_ctrl_f_open_hints(workspace):
    workspace.thread('hint-peer', 'hints')
    async with workspace.app(size=(160, 55)) as ui:
        app, _pilot = ui.textual
        app.saved_settings.set(SETTINGS.ui.key_mode, VimInsert)
        await ui.until(lambda: app.screen._compositor.activation_scene().targets,
                       why='published hint targets')
        app.screen.query_one(CommsSidebar).focus()
        for key in ('f', 'ctrl+f'):
            await ui.press(key)
            await ui.until(lambda: any(label.display for label in app.screen.query(HintLabel)),
                           why=f'{key} to show hint labels')
            await ui.press('escape')
            await ui.until(lambda: not app.screen.query(HintSession), why=f'{key} hints to close')
