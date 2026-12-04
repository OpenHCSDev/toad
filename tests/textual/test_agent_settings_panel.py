"""Textual-facing: what the user types into a view's object-only Settings page reaches Core
at that view's scope when they leave the page."""

from agent_comms.registry.agent_settings import AgentSettings
from agent_comms.registry.agent_settings_wire import (
    ChannelSettingsScope,
    ThreadSettingsScope,
)


async def test_typed_settings_reach_core_on_leaving_the_page(workspace):
    from textual.widgets import Collapsible
    from toad.configured_view import SettingsProperties
    from toad.forms.object_configuration import ObjectValueView
    from toad.widgets.side_bar import PanelMenu

    workspace.comms.channels.create_tag('settings')
    peer = workspace.thread('settings-peer')
    core = AgentSettings.at(workspace.comms.root)
    channel_scope = ChannelSettingsScope('#settings')
    thread_scope = ThreadSettingsScope(workspace.project.name, peer.name)

    def owner_prompts(scope) -> int:
        return core.resolve(scope).values.rule_gate.owner_prompts

    async with workspace.app(size=(140, 45)) as ui:
        app, pilot = ui.textual
        # 1. Channel view edits only the orthogonal channel scope; no Core agent groups read there.
        channel = await ui.open_channel('#settings', actor=workspace.viewer)
        view = app.workspace_sessions.require(channel)
        bar = await ui.revealed(view.thread_sidebar)
        menu = bar.query_one(PanelMenu)
        entry = next(e for e in menu.entries if isinstance(e.widget, SettingsProperties))
        panel = entry.widget
        menu.picker.value = entry

        await ui.until(lambda: panel.selected_scope == channel_scope and panel.agent_state() is not None,
                       why='Core answered for the channel scope')
        assert panel.agent_groups() == ()
        assert not hasattr(panel, '_scope_select')

        # 2. DM/thread view edits only that thread scope and persists typed edits to Core on leave.
        dm = await ui.open_direct(peer.name, actor=workspace.viewer)
        dm_view = app.workspace_sessions.require(dm)
        dm_bar = await ui.revealed(dm_view.thread_sidebar)
        dm_menu = dm_bar.query_one(PanelMenu)
        dm_entry = next(e for e in dm_menu.entries if isinstance(e.widget, SettingsProperties))
        dm_panel = dm_entry.widget
        dm_menu.picker.value = dm_entry

        def agent_forms():
            state = dm_panel.agent_state()
            return [form for form in dm_panel._forms if form.state is state and form.is_mounted]

        await ui.until(lambda: dm_panel.selected_scope == thread_scope and bool(agent_forms()),
                       why='thread agent forms on the page')
        next(section for section in dm_panel.query(Collapsible) if str(section.title) == 'Agent').collapsed = False

        def owner_prompts_field():
            return next((part for form in agent_forms() for part in form.query(ObjectValueView)
                         if part.field.path.value == 'rule_gate.owner_prompts'), None)

        await ui.until(owner_prompts_field, why='thread owner prompts field shown')
        field = owner_prompts_field()
        assert field.editor.value == ''
        await ui.until(lambda: field.editor.region.height > 0, why='the opened agent section laid out')
        dm_panel._sections.scroll_to_widget(field.editor, animate=False, immediate=True)
        await pilot.pause()
        await pilot.click(field.editor)
        await pilot.press('7')
        assert field.editor.value == '7'

        dm_menu.picker.value = next(e for e in dm_menu.entries if e is not dm_entry)
        await ui.until(lambda: owner_prompts(thread_scope) == 7, why='thread edit persisted to Core')
