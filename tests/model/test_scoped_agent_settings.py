"""Scoped Core agent settings (Global -> Project -> [Channel] -> Thread) over ObjectState."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_comms.execution.pi_vocabulary import LowThinkingLevel
from agent_comms.installer.harness_install import InstalledHarness
from agent_comms.messaging.display_references import ProjectReferences
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.agent_settings import AgentSettings, setting_paths
from agent_comms.registry.agent_settings_wire import (
    AgentSettingsScope,
    ChannelSettingsScope,
    GlobalSettingsScope,
    ProjectSettingsScope,
    ThreadSettingsScope,
)
from agent_comms.registry.thread_model import DeclaredModel
from agent_comms.team.rule_deal import FullDealMode, OffRuleCheckPolicy, RequiredRuleCheckPolicy
from agent_comms.transport.tools.sidebar import (
    CommsAgentSettingsTool,
    CommsSetAgentSettingsTool,
)
from objectstate import ObjectStateRegistry, set_base_config_type
from PySide6.QtWidgets import QApplication, QComboBox, QWidget
from pyqt_reactive.forms.parameter_form_manager import ParameterFormManager
from pyqt_reactive.widgets.shared.clickable_help_components import GroupBoxWithHelp

from toad.client.agent_settings_state import AgentSettingsChain
from toad.client.settings_panel import SettingsPanel
from toad.forms.editors import (
    ChoicesEditor,
    EnumEditor,
    IntEditor,
    StructuredEditor,
)
from toad.forms.object_configuration import ObjectFormView
from toad.navigation_target import (
    ChannelTarget,
    DirectTarget,
    FeedTarget,
    NoTarget,
    ThreadTarget,
)
from toad.markdown_links import LinkContext
from toad.preferences import DiffSettings, SavedSettings, ToadSettings
from toad.qt.lines import QtLineRenderer
from toad.qt.menu import QtMenu
from toad.qt.placement import QtSettingsProperties, sourced_form
from toad.qt.sidebar_panel import QtSidebarPanelFrame
from toad.qt.theme import current_scheme

# Base MRO lattice groups + each installed CLI's model group on the agent-settings root.
LATTICE_BASE_GROUPS = ["cli_models", "reasoning", "service_tier"]
CLI_GROUPS = [harness.declared_name for harness in InstalledHarness.members_with(InstalledHarness)]


def scope_field(form: ParameterFormManager, path: str):
    """The editor and label OpenHCS's form draws for the setting at ``path``. The form builds
    its nested groups over a few turns of the event loop, so this lets them finish."""
    for _turn in range(100):
        for manager in (form, *form.findChildren(ParameterFormManager)):
            for name, widget in manager.widgets.items():
                if manager._object_state_path_for_field(name).value == path:
                    return widget, manager.labels[name]
        QApplication.processEvents()
    raise AssertionError(f"the form draws no {path}")


def source_line(form: ParameterFormManager, path: str) -> str | None:
    """Provenance tooltip on the setting's label (inline source spam stays hidden)."""
    _editor, label = scope_field(form, path)
    QApplication.processEvents()
    assert label.source is None, f"expected no inline source spam under {path}, got {label.source!r}"
    return label.toolTip()


@pytest.fixture(scope="module")
def qt_app() -> QApplication:
    set_base_config_type(ToadSettings)
    return QApplication.instance() or QApplication([])


def test_agent_settings_chain_inheritance_provenance_reset_and_forms(
    qt_app: QApplication, tmp_path: Path
) -> None:
    del qt_app
    core_settings = AgentSettings.at(tmp_path)
    global_scope = GlobalSettingsScope()
    project_scope = ProjectSettingsScope("agent-comms")
    thread_scope = ThreadSettingsScope("agent-comms", "toad-qt")

    core_settings.update_scope(project_scope, {"thread.thinking_level": "low", "rule_gate.mode": "full"})
    core_settings.update_scope(thread_scope, {"rule_gate.required_reads": "off"})

    projection = core_settings.projection(thread_scope)
    emitted: list[tuple[AgentSettingsScope, dict[str, object]]] = []
    chain = AgentSettingsChain(projection, lambda s, u: emitted.append((s, u)))
    try:
        assert chain.scopes == (global_scope, project_scope, thread_scope)
        thread_state = chain.state_for(thread_scope)
        assert thread_state.visual_scope_id == thread_scope.scope_id

        # Both Qt (the sidebar panel's form) and Textual render every GlobalAgentSettings
        # field (thread + cli_inbox + rule_gate + each installed CLI's model group), each a
        # choice where the TUI offers one.
        qt_form = sourced_form(thread_state)
        tui_form = ObjectFormView.whole(thread_state)
        assert len(tui_form.values) == len(setting_paths())
        assert isinstance(tui_form.values["thread.model"].editor, ChoicesEditor)
        assert isinstance(tui_form.values["thread.thinking_level"].editor, ChoicesEditor)
        assert isinstance(tui_form.values["thread.service_tier"].editor, EnumEditor)
        assert isinstance(tui_form.values["cli_inbox.transport"].editor, EnumEditor)
        assert isinstance(tui_form.values["rule_gate.mode"].editor, ChoicesEditor)
        assert isinstance(tui_form.values["rule_gate.owner_prompts"].editor, IntEditor)
        assert isinstance(tui_form.values["rule_gate.refresh_remaining"].editor, StructuredEditor)
        for path, view in tui_form.values.items():
            editor, _label = scope_field(qt_form, path)
            assert isinstance(editor, QComboBox) == isinstance(view.editor, (ChoicesEditor, EnumEditor)), path

        assert thread_state.get_resolved_value("thread.thinking_level") is LowThinkingLevel
        assert thread_state.get_resolved_value("rule_gate.mode") is FullDealMode
        assert thread_state.get_resolved_value("rule_gate.required_reads") is OffRuleCheckPolicy
        assert source_line(qt_form, "thread.thinking_level") == "Inherited from Project agent-comms"
        assert source_line(qt_form, "rule_gate.mode") == "Inherited from Project agent-comms"
        assert source_line(qt_form, "rule_gate.required_reads") == "Override for Thread toad-qt"
        assert source_line(qt_form, "rule_gate.audit") == "Built-in default"

        # Edit thread.model -> emits only thread scope and updates provenance live.
        emitted.clear()
        thread_state.field("thread.model").edit(DeclaredModel("anthropic/claude-opus-4-6"))
        assert emitted == [(thread_scope, {"thread.model": "anthropic/claude-opus-4-6"})]
        assert source_line(qt_form, "thread.model") == "Override for Thread toad-qt"

        # Reset thread.model -> emits None and falls back to built-in default.
        emitted.clear()
        thread_state.field("thread.model").reset()
        assert emitted == [(thread_scope, {"thread.model": None})]
        assert source_line(qt_form, "thread.model") == "Built-in default"

        # Edit Project scope -> emits ONLY Project scope (no spurious child writes) and cascades live.
        emitted.clear()
        project_state = chain.state_for(project_scope)
        project_state.field("rule_gate.audit").edit(RequiredRuleCheckPolicy)
        assert emitted == [(project_scope, {"rule_gate.audit": "required"})]
        assert thread_state.get_resolved_value("rule_gate.audit") is RequiredRuleCheckPolicy
        assert source_line(qt_form, "rule_gate.audit") == "Inherited from Project agent-comms"

        qt_form.deleteLater()
    finally:
        prefix = chain._prefix
        chain.close()
        assert ObjectStateRegistry.get_by_scope(prefix) is None


def test_qt_settings_panel_edits_only_its_object_scope_without_scope_borders(
    qt_app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SavedSettings, "path", classmethod(lambda cls: tmp_path / "toad.json"))
    core_settings = AgentSettings.at(tmp_path)
    calls: list[object] = []

    class FakeCore:
        def call(self, request):
            calls.append(request)
            if isinstance(request, CommsAgentSettingsTool):
                return core_settings.projection(AgentSettingsScope.parse(request.scope))
            if isinstance(request, CommsSetAgentSettingsTool):
                return core_settings.update_scope(
                    AgentSettingsScope.parse(request.scope),
                    request.values,
                )
            raise AssertionError(f"Unexpected request: {request!r}")

    class ImmediatePreparation:
        async def run_thread(self, work):
            return work()

    class DummyRenderer:
        def themed(self, _widget, callback) -> None:
            callback()

        def theme(self, _colour) -> str:
            return "#88c0d0"

    core = FakeCore()
    app = SimpleNamespace(
        coordination_access=SimpleNamespace(
            observing=lambda _root: SimpleNamespace(core=core),
            open_current=lambda: SimpleNamespace(core=core),
        ),
        preparation=ImmediatePreparation(),
        show_error=lambda error, title: pytest.fail(f"{title}: {error}"),
        saved_settings=SavedSettings(),
    )
    thread_scope = ThreadSettingsScope("agent-comms", "toad-qt")
    view = SimpleNamespace(
        coordination_root=str(tmp_path),
        settings_target=lambda: (thread_scope, ""),
        settings_scopes=lambda: thread_scope.ancestry(),
    )

    def agent_forms(panel: QtSettingsProperties) -> list[ParameterFormManager]:
        return [form for form in panel._forms if form.state is panel.agent_state()]

    async def exercise() -> None:
        # 1. Thread sidebar edits ONLY the thread object (no scope_combo dropdown).
        panel = QtSettingsProperties(app, view, DummyRenderer())
        await panel.load_agent_settings()
        assert not hasattr(panel, "scope_combo")
        assert panel.scope_header.text() == "Thread toad-qt"
        next(frame for frame in panel.findChildren(QtSidebarPanelFrame) if frame.panel_title == "Agent")._chevron.click()
        assert isinstance(calls[-1], CommsAgentSettingsTool)
        assert calls[-1].scope == thread_scope.scope_id

        # No scope border chrome on section frames, nested forms, or Core agent GroupBoxWithHelp.
        assert all(form._scope_color_scheme is None for form in panel._forms)
        agent_boxes = panel.findChildren(GroupBoxWithHelp)
        assert agent_boxes and all(b._scope_color_scheme is None for b in agent_boxes)

        # At the thread scope Core reads base lattice groups, its rule gate, and CLI model groups.
        assert [group.path.value for group in panel.agent_groups()] == [
            *LATTICE_BASE_GROUPS, "rule_gate", *CLI_GROUPS
        ]
        assert agent_forms(panel)

        # 2. Dedicated Global Settings panel edits Global scope ("") without scope borders.
        global_panel = QtSettingsProperties(app, None, DummyRenderer(), scope=GlobalSettingsScope())
        await global_panel.load_agent_settings()
        assert not hasattr(global_panel, "scope_combo")
        assert global_panel.scope_header.text() == "Global"
        assert all(form._scope_color_scheme is None for form in global_panel._forms)
        next(frame for frame in global_panel.findChildren(QtSidebarPanelFrame) if frame.panel_title == "Agent")._chevron.click()
        assert [group.path.value for group in global_panel.agent_groups()] == [
            *LATTICE_BASE_GROUPS, "thread", "rule_gate", *CLI_GROUPS
        ]
        thread_form = next(f for f in agent_forms(global_panel) if f.field_id == "thread")
        thinking, _label = scope_field(thread_form, "thread.thinking_level")
        thinking.setCurrentIndex(thinking.findText("low"))
        await asyncio.gather(*tuple(global_panel._tasks))
        assert isinstance(calls[-1], CommsSetAgentSettingsTool)
        assert calls[-1].scope == ""
        assert calls[-1].values == {"thread.thinking_level": "low"}

        # 3. Reloading thread panel inherits the Global thinking_level live in Core's chain.
        await panel.load_agent_settings()
        assert panel.agent_state().get_resolved_value("thread.thinking_level") is LowThinkingLevel

        prefix = panel._chain._prefix
        global_prefix = global_panel._chain._prefix
        panel.release_page()
        global_panel.release_page()
        assert ObjectStateRegistry.get_by_scope(prefix) is None
        assert ObjectStateRegistry.get_by_scope(global_prefix) is None

    asyncio.run(exercise())


def test_non_global_scopes_hide_global_only_sections_and_fields(
    qt_app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SavedSettings, "path", classmethod(lambda cls: tmp_path / "toad.json"))
    saved = SavedSettings()

    class DummyRenderer:
        def themed(self, _widget, callback) -> None:
            callback()

        def theme(self, _colour) -> str:
            return "#88c0d0"

    app = SimpleNamespace(
        saved_settings=saved,
        coordination_access=SimpleNamespace(
            observing=lambda _root: SimpleNamespace(core=None),
            open_current=lambda: SimpleNamespace(core=None),
        ),
        preparation=SimpleNamespace(),
        show_error=lambda error, title: pytest.fail(f"{title}: {error}"),
    )
    thread_scope = ThreadSettingsScope("agent-comms", "toad-qt")
    thread_view = SimpleNamespace(
        coordination_root=str(tmp_path),
        settings_target=lambda: (thread_scope, ""),
        settings_scopes=lambda: thread_scope.ancestry(),
    )
    panel = QtSettingsProperties(app, thread_view, DummyRenderer())
    channel_panel = QtSettingsProperties(app, None, DummyRenderer(), scope=ChannelSettingsScope("#comms"))
    global_panel = QtSettingsProperties(app, None, DummyRenderer(), scope=GlobalSettingsScope())
    try:
        thread_sections = [frame.panel_title for frame in panel.findChildren(QtSidebarPanelFrame)]
        assert thread_sections == ["Interface", "Agent", "Tool calls"], thread_sections
        ui_frame = next(f for f in panel.findChildren(QtSidebarPanelFrame) if f.panel_title == "Interface")
        ui_frame._chevron.click()
        ui_form = panel._forms[0]
        assert "column_width" in ui_form.widgets
        assert "theme" not in ui_form.widgets
        assert "navigation_bar" not in ui_form.widgets

        channel_sections = [frame.panel_title for frame in channel_panel.findChildren(QtSidebarPanelFrame)]
        assert channel_sections == ["Interface", "Sidebar", "Agent", "Tool calls"], channel_sections

        global_sections = [frame.panel_title for frame in global_panel.findChildren(QtSidebarPanelFrame)]
        assert {"Interface", "Notifications", "Sidebar", "Agent", "Tool calls", "Shell", "Diff view"} <= set(global_sections)
    finally:
        panel.release_page()
        channel_panel.release_page()
        global_panel.release_page()


def test_navigation_target_settings_scopes_and_labels() -> None:
    view = SimpleNamespace(
        navigation_context=SimpleNamespace(
            project_path=Checkout(Path("/work/projects/agent-comms"))
        ),
        view_project=lambda: Checkout(Path("/work/projects/openhcs")),
    )
    fallback_view = SimpleNamespace(
        navigation_context=SimpleNamespace(
            project_path=Checkout(Path("/work/projects/agent-comms"))
        ),
    )
    assert NoTarget().settings_target(view) == (GlobalSettingsScope(), "")
    assert FeedTarget().settings_target(view) == (GlobalSettingsScope(), "")
    assert ChannelTarget("#comms").settings_target(view) == (
        ChannelSettingsScope("#comms"),
        "",
    )
    # Thread targets use the thread's real checkout when available, falling back to navigation_context.
    assert ThreadTarget("toad-qt").settings_target(view) == (
        ThreadSettingsScope("openhcs", "toad-qt"),
        "",
    )
    assert DirectTarget("comms-a").settings_target(fallback_view) == (
        ThreadSettingsScope("agent-comms", "comms-a"),
        "",
    )
    from toad.thread_identity import LocalThreadIdentity, NoThreadIdentity
    assert NoThreadIdentity().navigation_target(ThreadTarget, NoTarget) == NoTarget()
    assert LocalThreadIdentity("toad-qt").navigation_target(ThreadTarget, NoTarget) == ThreadTarget("toad-qt")
    assert GlobalSettingsScope().label == "Global"
    assert ProjectSettingsScope("agent-comms").label == "Project agent-comms"
    assert ChannelSettingsScope("#comms").label == "Channel #comms"
    assert ThreadSettingsScope("agent-comms", "toad-qt").label == "Thread toad-qt"
    assert SettingsPanel.panel_spec.title == "Settings"


def test_channel_sort_menu_uses_visual_inherited_cue_and_inline_reset_button(
    qt_app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_comms.display_order import CreatedChannelSort, LastActivityThreadSort, NameChannelSort
    from toad.client.menu_entry import MenuRowDisplay
    from toad.client.sort_control import ChannelListOrder, ChannelMemberOrder, ChannelSortForm, ThreadSortForm
    from toad.qt.menu import QtMenuRow

    monkeypatch.setattr(SavedSettings, "path", classmethod(lambda cls: tmp_path / "toad.json"))
    saved = SavedSettings()
    app = SimpleNamespace(
        saved_settings=saved,
        channel_settings=lambda ch: saved.scope_settings(ChannelSettingsScope(ch).ancestry()),
        channel_thread_sort=lambda ch: saved.thread_sort_order(
            saved.resolved_scope_settings(ChannelSettingsScope(ch).ancestry())
        ),
    )

    class ProbeNestedSort(ChannelMemberOrder):
        def __init__(self, scope: str) -> None:
            self.scope = scope
            self.form_type = ThreadSortForm
            self.form = ThreadSortForm(app.channel_thread_sort(scope))

        def sort_app(self):
            return app

        def schedule_settings_save(self, _settings) -> None:
            pass

    control = ProbeNestedSort("#nra")
    items = control.settings_menu_items()
    toggles = [item for item in items if item.label != "↺ Reset all"]
    reset_all = items[-1]
    assert reset_all.label == "↺ Reset all"
    assert reset_all.inherited is True
    # Inherited toggles: clean label (no parenthetical provenance text), inherited=True, tooltip set, no per-field reset row.
    assert toggles
    assert all("(" not in item.label and "Reset" not in item.label for item in toggles)
    assert all(item.inherited is True and item.inline_action is None for item in toggles)
    assert all(item.tooltip == "Inherited from Global" for item in toggles)

    # Toggle "Show stopped" -> local override on Channel #nra: bright (inherited=False) + inline [↺] on the SAME row.
    stopped = next(item for item in toggles if "Show stopped" in item.label)
    stopped.run()
    updated = control.settings_menu_items()
    assert len(updated) == len(items), "per-field reset must be inline on the same row"
    stopped_after = next(item for item in updated if "Show stopped" in item.label)
    assert stopped_after.inherited is False
    assert stopped_after.tooltip == "Override for Channel #nra"
    assert stopped_after.inline_action is not None and stopped_after.inline_action.label == "↺"
    assert updated[-1].label == "↺ Reset all" and updated[-1].inherited is False

    # QtMenuRow renders the inline [↺] button on the exact same row and clicking it resets cleanly.
    chosen: list[object] = []
    row = QtMenuRow(stopped_after, MenuRowDisplay(), lambda entry: (chosen.append(entry), entry.run()))
    assert row.inline_button is not None and row.inline_button.text() == "↺"
    row.inline_button.click()
    assert chosen
    reset_items = control.settings_menu_items()
    stopped_reset = next(item for item in reset_items if "Show stopped" in item.label)
    assert stopped_reset.inherited is True and stopped_reset.inline_action is None
    assert reset_items[-1].inherited is True
    row.deleteLater()

    # Nested Reset all clears both channel thread_sort and filter overrides at once.
    control.visibility_state().field("sidebar.thread_sort").edit(LastActivityThreadSort)
    stopped.run()
    assert control.settings_menu_items()[-1].inherited is False
    control.settings_menu_items()[-1].run()
    assert control.visibility_state().parameters["sidebar.thread_sort"] is None
    assert control.visibility_state().parameters["sidebar.show_stopped"] is None
    assert control.settings_menu_items()[-1].inherited is True

    # Global sort ("Channels" header) also provides Reset all + inline resets for customized defaults.
    picked_orders: list[type] = []

    class ProbeGlobalSort(ChannelListOrder):
        def __init__(self) -> None:
            self.scope = "channels"
            self.form_type = ChannelSortForm
            self.form = ChannelSortForm(NameChannelSort)

        def sort_app(self):
            return app

        def schedule_settings_save(self, _settings) -> None:
            pass

        def select_order(self, order) -> None:
            picked_orders.append(order)
            self.form = ChannelSortForm(order)

    global_control = ProbeGlobalSort()
    g_items = global_control.settings_menu_items()
    assert g_items[-1].label == "↺ Reset all" and g_items[-1].inherited is True
    global_control.select_order(CreatedChannelSort)
    next(i for i in g_items if "Show stopped" in i.label).run()
    g_after = global_control.settings_menu_items()
    assert g_after[-1].inherited is False
    g_after[-1].run()
    assert picked_orders[-1] is NameChannelSort
    assert saved.state.fields.sidebar.show_stopped is True
    assert global_control.settings_menu_items()[-1].inherited is True


def test_qt_settings_panel_respects_app_theme_color_scheme(
    qt_app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pyqt_reactive.theming import ColorScheme, ThemeManager
    from ui_theme.catalog import SCHEMES

    monkeypatch.setattr(SavedSettings, "path", classmethod(lambda cls: tmp_path / "toad.json"))
    custom_scheme = ColorScheme.from_theme(SCHEMES[0])
    app = SimpleNamespace(
        saved_settings=SavedSettings(),
        theme=ThemeManager(custom_scheme),
        coordination_access=SimpleNamespace(
            observing=lambda _root: SimpleNamespace(core=None),
            open_current=lambda: SimpleNamespace(core=None),
        ),
        preparation=SimpleNamespace(),
        show_error=lambda error, title: pytest.fail(f"{title}: {error}"),
    )

    class DummyRenderer:
        def themed(self, _widget, callback) -> None:
            callback()

        def theme(self, _colour) -> str:
            return "#aabbcc"

    panel = QtSettingsProperties(app, None, DummyRenderer(), scope=GlobalSettingsScope())
    try:
        ui_frame = next(f for f in panel.findChildren(QtSidebarPanelFrame) if f.panel_title == "Interface")
        ui_frame._chevron.click()
        assert panel._forms
        assert panel._forms[0].color_scheme == custom_scheme
    finally:
        panel.release_page()

