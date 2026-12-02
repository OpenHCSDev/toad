"""Textual-facing: what the user types into the Agent settings page reaches Core at the scope
the page showed, when they switch scope and when they leave the page."""

from agent_comms.registry.agent_settings import AgentSettings
from agent_comms.registry.agent_settings_wire import ChannelSettingsScope, ProjectSettingsScope


async def test_typed_settings_reach_core_on_scope_switch_and_on_leaving_the_page(workspace):
    from textual.widgets import Select
    from textual.widgets._select import SelectOverlay
    from toad.configured_view import AgentSettingsProperties
    from toad.forms.object_configuration import ObjectValueView
    from toad.widgets.side_bar import PanelMenu

    workspace.comms.channels.create_tag('settings')
    core = AgentSettings.at(workspace.comms.root)
    channel_scope = ChannelSettingsScope('project', '#settings')
    project_scope = ProjectSettingsScope('project')

    def owner_prompts(scope) -> int:
        return core.resolve(scope).values.rule_gate.owner_prompts

    async with workspace.app(size=(140, 45)) as ui:
        app, pilot = ui.textual
        channel = await ui.open_channel('#settings', actor=workspace.viewer)
        view = app.workspace_sessions.require(channel)
        bar = await ui.revealed(view.thread_sidebar)
        menu = bar.query_one(PanelMenu)
        entry = next(e for e in menu.entries if isinstance(e.widget, AgentSettingsProperties))
        panel = entry.widget
        menu.picker.value = entry

        async def type_owner_prompts(scope, text: str) -> None:
            await ui.until(lambda: panel._selected_scope == scope and panel._form is not None
                           and panel._form.state is panel._chain.state_for(scope),
                           why=f'{scope.label} form on the page')

            def owner_prompts_field():
                return next((part for part in panel._form.query(ObjectValueView)
                             if part.field.path.value == 'rule_gate.owner_prompts'), None)

            await ui.until(owner_prompts_field, why=f'{scope.label} owner prompts field shown')
            field = owner_prompts_field()
            assert field.editor.value == ''
            field.editor.scroll_visible(animate=False, immediate=True)
            await pilot.pause()
            await pilot.click(field.editor)
            await pilot.press(*text)
            assert field.editor.value == text

        # Typed at the channel scope, then the scope switches: the channel's layer keeps it.
        await type_owner_prompts(channel_scope, '7')
        # While a scope is chosen, the scope picker's drop-down lists exactly the scopes: no
        # dead blank row that picks nothing.
        scope_select = panel._scope_select
        scopes = [value for _, value in scope_select._options if value is not Select.NULL]
        assert scopes and scope_select.query_one(SelectOverlay).option_count == len(scopes)
        panel._scope_select.value = project_scope
        await ui.until(lambda: owner_prompts(channel_scope) == 7, why='channel edit persisted to Core')

        # Typed at the project scope, then the user leaves the page for another settings page.
        await type_owner_prompts(project_scope, '5')
        menu.picker.value = next(e for e in menu.entries if e is not entry)
        await ui.until(lambda: owner_prompts(project_scope) == 5, why='project edit persisted to Core')

        # The channel's own value still overrides what its project now says.
        assert owner_prompts(channel_scope) == 7
