"""Workspace navigation keys operate original tabs; editors retain typed capitals."""

from toad.settings_schema import SETTINGS
from toad.widgets.side_bar import ThreadSidebar
from toad.widgets.channels_sidebar import ChannelsSidebar
from toad.key_modes import VimInsert
from textual.command import CommandPalette
from textual.widgets import Input, OptionList
from toad.widgets.comms_menu import ContextMenu
from toad.application_actions import VimSidebarAction
from toad.client.application_actions import (
    CycleTabAction, MoveTabAction, VisitedBackAction, VisitedForwardAction, VisitedTabAction,
)
from toad.widgets.side_bar import MainMenuButton, SideBar
from toad.widgets.sidebar_chrome import SidebarAction


async def test_history_tab_selection_and_persisted_reorder_keep_original_tabs(workspace):
    async with workspace.app(size=(130, 42)) as ui:
        app, pilot = ui.textual
        app.saved_settings.set(SETTINGS.ui.key_mode, VimInsert)
        first = ui.selected_tab
        await ui.press('escape')
        second = await ui.new_session()
        await ui.press('escape')
        third = await ui.new_session()
        await ui.press('escape')
        originals = app.tab_order.names

        # Commands stay available from Insert even though their keys belong to
        # editing. The menu offers only shown leaves: no family base, and no Vim key
        # command (each declares show=False), which the palette still offers.
        await ui.press('i')
        assert ui.conversation.prompt.prompt_text_area.editing_mode.accepts_text
        assert await pilot.click(MainMenuButton)
        await ui.until(lambda: isinstance(app.screen, ContextMenu), why='the application menu')
        options = app.screen.options
        actions = [options.get_option_at_index(index).action for index in range(options.option_count)]
        bases = {CycleTabAction, VisitedTabAction, VimSidebarAction, MoveTabAction}
        assert not bases.intersection(type(action) for action in actions)
        assert VisitedBackAction not in {type(action) for action in actions}
        await ui.press('escape')
        await ui.until(lambda: not isinstance(app.screen, ContextMenu), why='the menu to close')

        await ui.press('ctrl+p')
        await ui.until(lambda: isinstance(app.screen, CommandPalette), why='the command palette')
        app.screen.query_one(Input).value = VisitedBackAction.title
        back = app.screen.query_one(OptionList)
        await ui.until(lambda: back.option_count == 1
                       and back.get_option_at_index(0).hit.text == VisitedBackAction.title,
                       why='the exact back command search result')
        await ui.press('enter')
        await ui.until(lambda: ui.selected_tab == second, why='palette history-back action')

        await ui.press('ctrl+p')
        await ui.until(lambda: isinstance(app.screen, CommandPalette), why='the command palette')
        app.screen.query_one(Input).value = 'Vim'
        options = app.screen.query_one(OptionList)
        def palette_labels():
            return [options.get_option_at_index(index).hit.text for index in range(options.option_count)]
        await ui.until(lambda: VisitedForwardAction.title in palette_labels(), why='Vim palette commands')
        assert not {'Vim cycle tab', 'Vim history', 'Vim sidebar', 'Vim move tab'}.intersection(palette_labels())
        app.screen.query_one(Input).value = VisitedForwardAction.title
        await ui.until(lambda: palette_labels() == [VisitedForwardAction.title],
                       why='the exact forward command search result')
        await ui.press('enter')
        await ui.until(lambda: ui.selected_tab == third, why='palette history-forward action')
        assert ui.conversation.prompt.prompt_text_area.editing_mode.accepts_text
        await ui.press('escape')
        await ui.until(
            lambda: ui.conversation.prompt.prompt_text_area.editing_mode.allows_application_commands,
            why='Neovim reports normal mode',
        )

        async def navigate(key, expected):
            editor = ui.conversation.prompt.prompt_text_area
            assert editor.has_focus and editor.editing_mode.allows_application_commands
            await ui.press(key)
            await ui.until(lambda: ui.selected_tab == expected, why=f'{key} selects its original tab')
            await ui.until(lambda: ui.conversation.prompt.prompt_text_area.has_focus,
                           why='the destination editor retains focus')
            assert ui.conversation.prompt.prompt_text_area.editing_mode.allows_application_commands

        await navigate('H', second)
        await navigate('H', first)
        await navigate('L', second)
        await navigate('L', third)
        await navigate('J', second)
        await navigate('K', third)

        # These same characters are text in insert mode, not navigation commands.
        editor = ui.conversation.prompt.prompt_text_area
        ui.conversation.prompt.enter_insert()
        await ui.press('H', 'J', 'K', 'L')
        assert editor.text == 'HJKL'
        assert ui.selected_tab == third
        assert app.tab_order.names == originals
        # Neovim owns Insert chords: Ctrl-K starts a digraph, not the
        # native TextArea's delete-line command. The workspace must yield.
        await ui.press('ctrl+shift+k', 'A', 'E')
        assert editor.text == 'HJKLÆ'
        assert ui.selected_tab == third and app.tab_order.names == originals
        await ui.press('ctrl+u')
        assert editor.text == ''
        await ui.press('H', 'J', 'K', 'L')

        await ui.press('escape')
        assert editor.has_focus
        await ui.press('ctrl+shift+j')
        moved = (originals[0], originals[2], originals[1])
        await ui.until(lambda: app.tab_order.names == moved, why='the selected tab moves left')
        assert ui.selected_tab == third
        assert tuple(tab.identity for tab in app.session_navigation.tabs) == moved
        database = await app.get_db()
        assert tuple(row.identity for row in await database.tab_list(app.tab_order.scopes)) == moved
        await ui.press('ctrl+shift+k')
        await ui.until(lambda: app.tab_order.names == originals, why='the same tab moves right')
        assert ui.selected_tab == third
        assert tuple(row.identity for row in await database.tab_list(app.tab_order.scopes)) == originals
        # Moving past the outside edge is a no-op, not a wrap to the other end.
        await ui.press('ctrl+shift+k')
        assert app.tab_order.names == originals and ui.selected_tab == third
        assert editor.text == 'HJKL'


async def test_sidebar_keys_follow_actual_edges_after_a_pointer_move(workspace):
    async with workspace.app(size=(130, 42)) as ui:
        app, pilot = ui.textual
        app.saved_settings.set(SETTINGS.ui.key_mode, VimInsert)
        channels = app.screen.query_one(ChannelsSidebar)
        thread = app.selected_session.query_one(ThreadSidebar)
        channels.reveal()
        thread.reveal()
        ui.conversation.prompt.focus()
        await ui.press('escape')
        assert ui.conversation.prompt.prompt_text_area.has_focus
        assert ui.conversation.prompt.prompt_text_area.editing_mode.allows_application_commands
        assert app.screen is app.workspace_screen
        await ui.step()
        await ui.press('ctrl+shift+h')
        assert channels.collapsed and not thread.collapsed
        await ui.press('ctrl+shift+h', 'ctrl+shift+l')
        assert not channels.collapsed and thread.collapsed
        await ui.press('ctrl+shift+l')
        assert not channels.collapsed and not thread.collapsed

        # The sidebar's native Input owns text and editor chords too; the
        # workspace's priority shortcuts cannot hijack its focused input.
        field = channels.query_one(Input)
        field.focus()
        selected, order = ui.selected_tab, app.tab_order.names
        await ui.press('H', 'J', 'K', 'L', 'ctrl+shift+h', 'ctrl+shift+l',
                       'ctrl+shift+j', 'ctrl+shift+k')
        assert field.value == 'HJKL' and field.has_focus
        assert ui.selected_tab == selected and app.tab_order.names == order
        assert not channels.collapsed and not thread.collapsed
        field.value = ''

        # Use the existing spatial control to move the right bar to the left.
        from toad.sidebar_placement import LeftSidebarEdge

        button = thread.query_one('#sidebar-left', SidebarAction)
        assert await pilot.click(button)
        await ui.step()
        assert thread.placement.side is channels.placement.side is LeftSidebarEdge
        ui.conversation.prompt.focus()
        assert ui.conversation.prompt.prompt_text_area.editing_mode.allows_application_commands
        await ui.press('ctrl+shift+l')
        assert not channels.collapsed and not thread.collapsed
        await ui.press('ctrl+shift+h')
        assert channels.collapsed and thread.collapsed
        await ui.press('ctrl+shift+h')
        assert not channels.collapsed and not thread.collapsed
        channels.toggle(focus=False)
        await ui.step()
        assert channels.collapsed and not thread.collapsed
        await ui.press('ctrl+shift+h')
        assert channels.collapsed and thread.collapsed
        await ui.press('ctrl+shift+h')
        assert not channels.collapsed and not thread.collapsed


async def test_workspace_keys_do_not_interrupt_editor_sequences(workspace):
    async with workspace.app(size=(120, 40)) as ui:
        app, _pilot = ui.textual
        app.saved_settings.set(SETTINGS.ui.key_mode, VimInsert)
        await ui.new_session()
        selected = ui.selected_tab
        editor = ui.conversation.prompt.prompt_text_area
        await ui.press(*'abcHdef')
        await ui.press('escape', '0', 'f', 'H')
        assert editor.cursor_location == (0, 3)
        assert ui.selected_tab == selected and editor.has_focus
        await ui.press('2', 'H')
        assert ui.selected_tab == selected and editor.has_focus
        await ui.press('v', 'H')
        assert ui.selected_tab == selected and editor.has_focus
        await ui.press('escape', 'd', 'H')
        assert ui.selected_tab == selected and editor.has_focus
        # H is a real linewise motion under the pending delete operator.
        # Its edit and undo must happen here, never turn into tab navigation.
        assert editor.text == ''
        await ui.press('u')
        assert editor.text == 'abcHdef'
        assert ui.selected_tab == selected and editor.has_focus
