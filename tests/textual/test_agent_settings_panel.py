"""Textual-facing: what the user types into the Settings page's agent section reaches Core at
the scope the page showed, when they switch scope and when they leave the page."""

from agent_comms.registry.agent_settings import AgentSettings
from agent_comms.registry.agent_settings_wire import (
    ChannelSettingsScope,
    GlobalSettingsScope,
    ProjectSettingsScope,
)


async def test_typed_settings_reach_core_on_scope_switch_and_on_leaving_the_page(workspace):
    from textual.widgets import Collapsible, Select
    from textual.widgets._select import SelectOverlay
    from toad.configured_view import SettingsProperties
    from toad.forms.object_configuration import ObjectValueView
    from toad.widgets.side_bar import PanelMenu

    workspace.comms.channels.create_tag('settings')
    core = AgentSettings.at(workspace.comms.root)
    channel_scope = ChannelSettingsScope('project', '#settings')
    project_scope = ProjectSettingsScope('project')
    global_scope = GlobalSettingsScope()

    def owner_prompts(scope) -> int:
        return core.resolve(scope).values.rule_gate.owner_prompts

    async with workspace.app(size=(140, 45)) as ui:
        app, pilot = ui.textual
        channel = await ui.open_channel('#settings', actor=workspace.viewer)
        view = app.workspace_sessions.require(channel)
        bar = await ui.revealed(view.thread_sidebar)
        menu = bar.query_one(PanelMenu)
        entry = next(e for e in menu.entries if isinstance(e.widget, SettingsProperties))
        panel = entry.widget
        menu.picker.value = entry

        def agent_forms():
            state = panel.agent_state()
            return [form for form in panel._forms if form.state is state and form.is_mounted]

        async def type_owner_prompts(scope, text: str) -> None:
            await ui.until(lambda: panel.selected_scope == scope and bool(agent_forms()),
                           why=f'{scope.label} agent form on the page')
            next(section for section in panel.query(Collapsible) if str(section.title) == 'Agent').collapsed = False

            def owner_prompts_field():
                return next((part for form in agent_forms() for part in form.query(ObjectValueView)
                             if part.field.path.value == 'rule_gate.owner_prompts'), None)

            await ui.until(owner_prompts_field, why=f'{scope.label} owner prompts field shown')
            field = owner_prompts_field()
            assert field.editor.value == ''
            await ui.until(lambda: field.editor.region.height > 0, why='the opened agent section laid out')
            panel._sections.scroll_to_widget(field.editor, animate=False, immediate=True)
            await pilot.pause()
            await pilot.click(field.editor)
            await pilot.press(*text)
            assert field.editor.value == text

        # A thread can sit in several channels, so Core reads no agent group at the channel
        # the page opens on.
        await ui.until(lambda: panel.selected_scope == channel_scope and panel.agent_state() is not None,
                       why='Core answered for the channel scope')
        assert panel.agent_groups() == ()

        # While a scope is chosen, the scope picker's drop-down lists exactly the scopes: no
        # dead blank row that picks nothing.
        scope_select = panel._scope_select
        scopes = [value for _, value in scope_select._options if value is not Select.NULL]
        assert scopes and scope_select.query_one(SelectOverlay).option_count == len(scopes)

        # Typed at the project scope, then the scope switches: the project's layer keeps it.
        panel._scope_select.value = project_scope
        await type_owner_prompts(project_scope, '7')
        panel._scope_select.value = global_scope
        await ui.until(lambda: owner_prompts(project_scope) == 7, why='project edit persisted to Core')

        # Typed at the global scope, then the user leaves the page for another settings page.
        await type_owner_prompts(global_scope, '5')
        menu.picker.value = next(e for e in menu.entries if e is not entry)
        await ui.until(lambda: owner_prompts(global_scope) == 5, why='global edit persisted to Core')

        # The project's own value still overrides what global now says.
        assert owner_prompts(project_scope) == 7
