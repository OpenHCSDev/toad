"""Textual-facing: a hidden view's thread sidebar keeps its styles and layout while the shared channels sidebar changes, and the first frame of an activated view already shows the sidebar as the user left it."""

from toad.widgets.side_bar import ThreadSidebar
from toad.widgets.channels_sidebar import ChannelsSidebar
from agent_comms.projects.checkouts import Checkout
from agent_comms.messaging.channel_targets import CommandTarget

from toad.app import ToadApp
from toad.widgets.side_bar import SideBar


async def test_view_menu_discovers_settings_and_keeps_each_objects_state(workspace):
    from toad.configured_view import AgentSettingsProperties, ObjectProperties, ViewActions
    from toad.forms.object_configuration import ObjectValueView
    from toad.preferences import SETTINGS
    from toad.widgets.side_bar import PanelMenu
    from toad.widgets.thread_comms import ThreadCommsSidebar

    workspace.comms.channels.create_tag('settings')
    preview = workspace.project / 'example.txt'
    preview.write_text('A viewed file\n')
    peer = workspace.thread('panel-owner')
    from agent_comms.team.pi_rule_gate import PiRedeal
    deal = PiRedeal.of(workspace.comms, peer)
    deal.start()
    async with workspace.app(size=(140, 45)) as ui:
        app, pilot = ui.textual
        original = ui.selected_tab
        channel = await ui.open_channel('#settings', actor=workspace.viewer)
        view = app.workspace_sessions.require(channel)
        bar = await ui.revealed(view.thread_sidebar)
        menu = bar.query_one(PanelMenu)
        assert not bar.query(ThreadCommsSidebar)
        assert len(menu.entries) > 2
        assert isinstance(menu.entries[0].widget, ViewActions)
        assert isinstance(menu.entries[1].widget, AgentSettingsProperties)
        assert all(isinstance(entry.widget, ObjectProperties) for entry in menu.entries[2:])
        assert len(menu.pages) == 1
        actions_widget = menu.entries[0].widget
        await ui.until(lambda: actions_widget._options.option_count > 0, why='channel right-click actions loaded')
        state = view.configuration_state
        assert state.identity == app.session_navigation.get(channel).identity
        ui_entry = next(entry for entry in menu.entries[2:] if entry.widget.field.path.value == 'ui')
        menu.picker.value = ui_entry
        await ui.until(lambda: bool(menu.query(ObjectValueView)), why='selected settings fields')
        assert 'ui.column_width' in {part.field.path.value for part in menu.query(ObjectValueView)}
        assert menu.region.width and menu.query_one(ObjectValueView).region.height
        other = next(entry for entry in menu.entries[2:] if entry is not ui_entry)
        menu.picker.value = other
        await ui.until(lambda: menu.navigation.panel_identity == other.widget.panel_identity, why='dropdown selection')
        menu.picker.value = ui_entry
        await ui.until(lambda: menu.navigation.panel_identity == ui_entry.widget.panel_identity, why='returning to settings')
        app.saved_settings.set(SETTINGS.ui.column_width, 83)
        assert state.fields.ui.column_width == 83
        width = next(part for part in menu.query(ObjectValueView)
                     if part.field.path.value == 'ui.column_width')
        await ui.until(lambda: width.editor.placeholder == '83', why='inherited width preview')
        assert width.editor.value == '' and width.editor.previewing
        width.editor.value = '83'
        width.editor.finish()
        assert state.parameters['ui.column_width'] == 83
        assert not width.editor.previewing
        state.field('ui.column_width').edit(91)
        app.saved_settings.set(SETTINGS.ui.column_width, 85)
        assert state.fields.ui.column_width == 91
        await width.reset.act()
        assert state.parameters['ui.column_width'] is None
        assert state.fields.ui.column_width == 85
        await ui.until(lambda: width.editor.placeholder == '85', why='reset restores lazy preview')
        assert width.editor.value == '' and width.editor.previewing
        file_mode = await ui.open_preview(preview)
        file_view = app.workspace_sessions.require(file_mode)
        file_bar = await ui.revealed(file_view.thread_sidebar)
        file_menu = file_bar.query_one(PanelMenu)
        assert file_view.configuration_state.identity == app.session_navigation.get(file_mode).identity
        assert file_view.configuration_state is not state
        assert not file_bar.query(ThreadCommsSidebar)
        assert isinstance(file_menu.entries[0].widget, ViewActions)
        assert isinstance(file_menu.entries[1].widget, AgentSettingsProperties)
        file_actions = file_menu.entries[0].widget
        await ui.until(lambda: file_actions._options.option_count > 0, why='file tab right-click actions loaded')
        assert tuple(entry.widget.field.path for entry in file_menu.entries[2:]) == tuple(
            entry.widget.field.path for entry in menu.entries[2:])
        # The same declarations remain discoverable; the declaring scope owns writes.
        global_field = file_view.configuration_state.field('notifications.enable_sounds')
        assert not global_field.allows_override
        before = app.saved_settings.state.fields.notifications.enable_sounds
        global_field.edit(not before)
        assert app.saved_settings.state.fields.notifications.enable_sounds is not before
        assert state.fields.notifications.enable_sounds is not before
        assert file_view.configuration_state.fields.notifications.enable_sounds is not before
        assert file_view.configuration_state.parameters['notifications.enable_sounds'] is None
        assert app.saved_settings.path().is_file()
        assert len(file_menu.entries) > 3
        notifications = next(entry for entry in file_menu.entries[2:]
                             if entry.widget.field.path.value == 'notifications')
        file_menu.picker.value = notifications
        await ui.until(lambda: notifications.widget.is_mounted, why='discovered notifications form')
        await ui.until(lambda: bool(notifications.widget.query(ObjectValueView)), why='global field controls')
        field_view = next(part for part in notifications.widget.query(ObjectValueView)
                          if part.field.path.value == 'notifications.enable_sounds')
        assert str(field_view.reset.label) == 'Reset'
        assert 'Global setting' in str(field_view.source.render())
        await ui.select_tab(channel)
        assert view.thread_sidebar is bar and bar.query_one(PanelMenu) is menu
        assert menu.picker.value is ui_entry
        scoped_entry = menu.entries[1]
        menu.picker.value = scoped_entry
        await ui.until(
            lambda: scoped_entry.widget._form is not None and scoped_entry.widget._form.is_mounted,
            why='scoped agent settings ObjectFormView mounted in Textual sidebar',
        )
        from dataclasses import fields
        from typing import get_type_hints
        from agent_comms.registry.agent_settings import AgentSettingsConfig
        hints = get_type_hints(AgentSettingsConfig)
        declared = {f"{section.name}.{leaf.name}" for section in fields(AgentSettingsConfig) for leaf in fields(hints[section.name])}
        assert set(scoped_entry.widget._form.values) == declared
        assert scoped_entry.widget._scope_select.display is True
        menu.picker.value = ui_entry
        await ui.until(lambda: menu.navigation.panel_identity == ui_entry.widget.panel_identity, why='back to ui settings')
        view.open_configuration()
        await ui.step()
        dialog = app.screen
        assert all(entry.widget.field.state is state for entry in dialog.form.entries)
        await ui.until(lambda: bool(dialog.query(ObjectValueView)), why='the shared context editor')
        dialog.dismiss_control()
        await ui.step()
        await ui.select_tab(original)
        native = app.workspace_sessions.require(original)
        await workspace.bind(native, 'panel-owner')
        native_bar = await ui.revealed(native.thread_sidebar)
        native_menu = native_bar.query_one(PanelMenu)
        from acp.schema import SetSessionConfigOptionResponse
        from support.agents import AppAgents
        from toad.configured_view import AgentProperties
        from toad.widgets.model_switcher import SessionForm
        agent = AppAgents(app).detached_agent('sidebar-settings')
        native.conversation.bind_agent(agent)
        agent.configuration.receive(SetSessionConfigOptionResponse.model_validate({'configOptions': [
            {'id': 'sample-budget', 'name': 'Budget', 'type': 'boolean', 'currentValue': True},
        ]}).config_options)
        agent_entry = next(entry for entry in native_menu.entries if isinstance(entry.widget, AgentProperties))
        native_menu.picker.value = agent_entry
        await ui.until(lambda: agent_entry.widget.is_mounted and bool(agent_entry.widget.query(SessionForm)),
                       why='the actual advertised session form')
        await ui.until(lambda: agent_entry.widget.form.represents(agent.configuration),
                       why='new advertisements replace the original fields')
        assert agent_entry.widget.form.prompt is native.conversation.prompt
        assert 'Budget' in {row.field.label for row in agent_entry.widget.form.values.values()}
        agent.configuration.receive(SetSessionConfigOptionResponse.model_validate({'configOptions': [
            {'id': 'sample-budget', 'name': 'Budget', 'type': 'boolean', 'currentValue': False},
            {'id': 'new-setting', 'name': 'New setting', 'type': 'boolean', 'currentValue': True},
        ]}).config_options)
        await ui.until(lambda: agent_entry.widget.form.represents(agent.configuration),
                       why='the sidebar follows the source update')
        assert 'New setting' in {row.field.label for row in agent_entry.widget.form.values.values()}
        relationships = next(entry for entry in native_menu.entries
                             if isinstance(entry.widget, ThreadCommsSidebar))
        native_menu.picker.value = relationships
        await ui.until(lambda: relationships.widget.is_mounted, why='the native relationship panel')
        assert relationships.widget.panel_visible
        relationships.widget._visible()
        from toad.widgets.session_thread_panels import SessionPanel
        assert set(SessionPanel.members_with(SessionPanel)) == {
            type(owner) for owner in native_bar._panel_owners}
        from agent_comms.cli_verbs.configure_rule_gate import ThreadRuleGateCliCommand
        from toad.configured_view import ActionProperties
        await ui.until(lambda: any(isinstance(entry.widget, ActionProperties)
                                  and entry.widget.definition.declaration is ThreadRuleGateCliCommand
                                  for entry in native_menu.entries), why='original rule-gate configuration')
        gate_entry = next(entry for entry in native_menu.entries
                          if isinstance(entry.widget, ActionProperties)
                          and entry.widget.definition.declaration is ThreadRuleGateCliCommand)
        native_menu.picker.value = gate_entry
        await ui.until(lambda: gate_entry.widget.is_mounted and bool(gate_entry.widget.form.values),
                       why='original backend rule-gate form')
        assert set(gate_entry.widget.form.values) == {
            field.name for field in gate_entry.widget.definition.editable_fields}
        from toad.widgets.comms_command_dialog import CommandPreparation
        await ui.until(lambda: not CommandPreparation.running_on(gate_entry.widget), why='gate choices loaded')
        gate_entry.widget.form.values['owner_prompts'].editor.value = '7'
        await gate_entry.widget.confirm()
        await ui.until(lambda: deal.current().owner_prompts == 7, why='original gate writer saves settings')
        dm = await ui.open_direct('panel-owner', actor=workspace.viewer)
        dm_view = app.workspace_sessions.require(dm)
        dm_bar = await ui.revealed(dm_view.thread_sidebar)
        dm_menu = dm_bar.query_one(PanelMenu)
        dm_relationships = next(entry for entry in dm_menu.entries
                                if isinstance(entry.widget, ThreadCommsSidebar))
        dm_menu.picker.value = dm_relationships
        await ui.until(lambda: dm_relationships.widget.is_mounted, why='DM original relationship panel')
        assert dm_relationships.widget.thread_identity.thread_incarnation() == peer.incarnation
        assert dm_view.thread_identity.thread_name() == workspace.viewer
        await ui.select_tab(original)
        settings_entry = next(entry for entry in native_menu.entries
                              if isinstance(entry.widget, ObjectProperties))
        native_menu.picker.value = settings_entry
        await ui.until(lambda: not relationships.widget.panel_visible, why='the hidden native panel')


class FrameApp(ToadApp):
    """Records the channels sidebar's collapsed state, width and panel visibility of every frame drawn while `frames` is a list."""


    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.frames = None

    def _display(self, screen, renderable):
        result = super()._display(screen, renderable)
        if (self.frames is not None and renderable is not None and not self._batch_count
                and screen is self.screen):
            sidebar = screen.query_one_optional(ChannelsSidebar)
            if sidebar is not None:
                self.frames.append((self.selected_mode, sidebar.collapsed, sidebar.size.width,
                                    sidebar.content_stack.display))
        return result


async def test_hidden_sidebars_keep_geometry_and_activated_views_first_frame_matches_intent(workspace):
    viewer = workspace.viewer
    workspace.comms.channels.create_tag("projection")
    workspace.comms.messaging.send_user_message(
        CommandTarget.named("#projection"), "Channel history", worktree=Checkout(workspace.project)
    )
    async with workspace.app(size=(120, 40), application=FrameApp) as ui:
        app, _ = ui.textual
        first = ui.selected_tab
        second = await ui.new_session()
        channel = await ui.open_channel("#projection", actor=viewer)
        modes = [first, second, channel]
        for mode in modes:
            await ui.select_tab(mode)
        await ui.select_tab(first)
        shared = app.screen.query_one(ChannelsSidebar)
        thread_bars = {mode: app.workspace_sessions.require(mode).query_one(ThreadSidebar)
                       for mode in modes}
        shared.reveal()
        await ui.step()
        hidden_styles = {mode: thread_bars[mode].styles.get_rules() for mode in (second, channel)}
        hidden_layouts = {mode: thread_bars[mode]._layout_updates for mode in (second, channel)}
        right_states = {mode: thread_bars[mode].collapsed for mode in modes}
        shared.toggle()
        await ui.step()
        assert shared.collapsed
        for mode in (second, channel):
            assert thread_bars[mode].styles.get_rules() == hidden_styles[mode]
            assert thread_bars[mode]._layout_updates == hidden_layouts[mode]
        shared.toggle()
        await ui.step()
        for mode in (second, channel):
            assert thread_bars[mode].styles.get_rules() == hidden_styles[mode]
            assert thread_bars[mode]._layout_updates == hidden_layouts[mode]

        # A one-way hidden collapse must be applied before its first frame,
        # for both native thread and channel views.
        shared.toggle()
        await ui.step()
        app.frames = []
        for mode in (second, channel):
            await ui.select_tab(mode)
            frames = [frame for frame in app.frames if frame[0] == mode]
            assert frames and all(collapsed and width == 3 and not panels
                                  for _, collapsed, width, panels in frames), frames
        app.frames = None
        shared.reveal()
        await ui.step()
        app.frames = []
        await ui.select_tab(first)
        frames = [frame for frame in app.frames if frame[0] == first]
        assert frames and all(not collapsed and width > 3 and panels
                              for _, collapsed, width, panels in frames), frames
        for mode in modes:
            assert thread_bars[mode].collapsed == right_states[mode]
