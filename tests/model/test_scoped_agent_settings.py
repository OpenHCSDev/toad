"""Scoped Core agent settings (Global -> Project -> [Channel] -> Thread) over ObjectState."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from agent_comms.execution.pi_vocabulary import LowThinkingLevel, ServiceTier
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.agent_settings import AgentSettings
from agent_comms.registry.agent_settings_wire import (
    AgentSettingsScope,
    ChannelSettingsScope,
    GlobalSettingsScope,
    ProjectSettingsScope,
    ThreadSettingsScope,
)
from agent_comms.registry.thread_model import DeclaredModel
from agent_comms.registry.thread_settings import (
    CliInboxSettings,
    CliTransportMode,
    CliWakePolicy,
    ThreadSettings,
)
from agent_comms.registry.threads import ExternalThread, NativeThread
from agent_comms.team.rule_deal import FullDealMode, RequiredRuleCheckPolicy
from agent_comms.transport.tools.sidebar import (
    CommsAgentSettingsTool,
    CommsSetAgentSettingsTool,
)
from objectstate import ObjectStateRegistry, set_base_config_type
from PySide6.QtWidgets import QApplication, QComboBox, QWidget
from pyqt_reactive.forms.parameter_form_manager import ParameterFormManager

from toad.client.thread_settings_layer import ThreadLayer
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
from toad.preferences import SavedSettings, ToadSettings
from toad.qt.config_window import ToadConfigWindow
from toad.qt.placement import QtSettingsProperties, sourced_form
from toad.qt.sidebar_panel import QtSidebarPanelFrame
from toad.qt.settings_screen import QtSettingsScreen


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
    """The line under the setting's label naming where its value comes from, once the form
    has redrawn from the latest change (it coalesces a change's redraw to the next turn)."""
    _editor, label = scope_field(form, path)
    QApplication.processEvents()
    return label.source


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
    channel_scope = ChannelSettingsScope("agent-comms", "#comms")
    thread_scope = ThreadSettingsScope("agent-comms", "toad-qt")

    core_settings.update_scope(
        project_scope,
        {"thread.thinking_level": "low", "cli_inbox.transport": "zmq_tcp"},
    )
    core_settings.update_scope(channel_scope, {"rule_gate.mode": "full"})
    core_settings.update_scope(thread_scope, {"thread.service_tier": "priority"})

    projection = core_settings.projection(thread_scope, channel="#comms")
    emitted: list[tuple[AgentSettingsScope, dict[str, object]]] = []
    chain = AgentSettingsChain(
        projection,
        lambda s, u: emitted.append((s, u)),
        layer=ThreadLayer(NativeThread),
    )
    try:
        assert chain.scopes == (global_scope, project_scope, channel_scope, thread_scope)
        thread_state = chain.state_for(thread_scope)

        # Both Qt (the sidebar panel's form) and Textual render all 14 GlobalAgentSettings
        # fields (thread + cli_inbox + rule_gate), each a choice where the TUI offers one.
        qt_form = sourced_form(thread_state)
        tui_form = ObjectFormView.whole(thread_state)
        assert len(tui_form.values) == 14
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
        assert thread_state.get_resolved_value("thread.service_tier") is ServiceTier.PRIORITY
        assert source_line(qt_form, "thread.thinking_level") == "Inherited from Project agent-comms"
        assert source_line(qt_form, "rule_gate.mode") == "Inherited from Channel #comms"
        assert source_line(qt_form, "thread.service_tier") == "Override for Thread toad-qt"
        assert source_line(qt_form, "rule_gate.audit") == "Built-in default"

        # A NativeThread layer binds LazyThreadSettings with live parent provenance.
        (native_cfg_state,) = chain.thread_config_states
        assert native_cfg_state.parameters["service_tier"] is ServiceTier.PRIORITY
        assert native_cfg_state.parameters["thinking_level"] is None
        assert native_cfg_state.get_resolved_value("thinking_level") is LowThinkingLevel
        source_scope, source_type = native_cfg_state.get_provenance("thinking_level")
        assert chain.inherited_text(source_scope) == "Inherited from Project agent-comms"
        assert source_type is ThreadSettings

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

    # ExternalThread DM tab binds LazyCliInboxSettings with wake_policy / transport inheritance.
    cli_emitted: list[tuple[AgentSettingsScope, dict[str, object]]] = []
    cli_chain = AgentSettingsChain(
        projection,
        lambda s, u: cli_emitted.append((s, u)),
        layer=ThreadLayer(ExternalThread),
    )
    try:
        (cli_cfg_state,) = cli_chain.thread_config_states
        assert cli_cfg_state.parameters["transport"] is None
        assert cli_cfg_state.get_resolved_value("transport") is CliTransportMode.ZMQ_TCP
        src_scope, src_type = cli_cfg_state.get_provenance("transport")
        assert cli_chain.inherited_text(src_scope) == "Inherited from Project agent-comms"
        assert src_type is CliInboxSettings
        cli_cfg_state.update_parameter("wake_policy", CliWakePolicy.MANUAL)
        assert cli_emitted == [(thread_scope, {"cli_inbox.wake_policy": "manual"})]
    finally:
        cli_chain.close()


def test_qt_settings_panel_round_trip_config_window_and_scope_switch(
    qt_app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SavedSettings, "path", classmethod(lambda cls: tmp_path / "toad.json"))
    core_settings = AgentSettings.at(tmp_path)
    calls: list[object] = []

    class FakeCore:
        def call(self, request):
            calls.append(request)
            if isinstance(request, CommsAgentSettingsTool):
                return core_settings.projection(
                    AgentSettingsScope.parse(request.scope), channel=request.channel
                )
            if isinstance(request, CommsSetAgentSettingsTool):
                return core_settings.update_scope(
                    AgentSettingsScope.parse(request.scope),
                    request.values,
                    channel=request.channel,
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
    target = (ThreadSettingsScope("agent-comms", "toad-qt"), "#comms")
    view = SimpleNamespace(
        coordination_root=str(tmp_path),
        settings_target=lambda: target,
        settings_scopes=lambda: target[0].ancestry(channel=target[1]),
        thread_identity=SimpleNamespace(settings_layer=lambda _observed: ThreadLayer(NativeThread)),
    )

    def agent_form(panel: QtSettingsProperties) -> ParameterFormManager:
        return next(form for form in panel._forms if form.state is panel.agent_state())

    async def exercise() -> None:
        panel = QtSettingsProperties(app, view, DummyRenderer())
        await panel.load_agent_settings()
        # A section's forms are built when it opens; the page keeps it open across scopes.
        next(frame for frame in panel.findChildren(QtSidebarPanelFrame) if frame.panel_title == "Agent")._chevron.click()
        assert isinstance(calls[-1], CommsAgentSettingsTool)
        assert panel.scope_combo.count() == 4
        assert panel.scope_combo.currentText() == "Thread toad-qt"
        assert agent_form(panel) is not None

        # Open ConfigWindow from the sidebar panel -> materializes scope + NativeThread tabs.
        config_win = panel.open_config_window()
        assert isinstance(config_win, ToadConfigWindow)
        assert [tab.spec.label for tab in config_win._tabs] == [
            "Global",
            "Project agent-comms",
            "Channel #comms",
            "Thread toad-qt",
            "Thread toad-qt (Native)",
        ]
        for _ in range(5):
            qt_app.processEvents()
        assert config_win._tabs[0].form_manager is not None

        # Switch to Project scope and edit thinking_level -> persists to Core and cascades to Thread.
        panel.select_scope(ProjectSettingsScope("agent-comms"))
        thinking, _label = scope_field(agent_form(panel), "thread.thinking_level")
        thinking.setCurrentIndex(thinking.findText("low"))
        await asyncio.gather(*tuple(panel._tasks))
        assert isinstance(calls[-1], CommsSetAgentSettingsTool)
        assert calls[-1].scope == "project::agent-comms"
        assert calls[-1].values == {"thread.thinking_level": "low"}

        # Switch back to Thread scope and confirm inherited value + provenance from Core.
        panel.select_scope(ThreadSettingsScope("agent-comms", "toad-qt"))
        form = agent_form(panel)
        assert form.state.get_resolved_value("thread.thinking_level") is LowThinkingLevel
        assert source_line(form, "thread.thinking_level") == "Inherited from Project agent-comms"
        thinking, _label = scope_field(form, "thread.thinking_level")
        assert thinking.currentIndex() == -1 and thinking._placeholder == "low"

        prefix = panel._chain._prefix
        panel.release_page()
        assert ObjectStateRegistry.get_by_scope(prefix) is None

    asyncio.run(exercise())


def test_qt_settings_screen_hosts_config_window_and_dm_tabs_declare_thread_subclasses(
    qt_app: QApplication, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(SavedSettings, "path", classmethod(lambda cls: tmp_path / "toad.json"))
    saved = SavedSettings()
    app = SimpleNamespace(saved_settings=saved)
    owner_widget = QWidget()
    ObjectStateRegistry.register(saved.state)
    try:
        screen = QtSettingsScreen(app, parent=owner_widget)  # type: ignore[arg-type]
        assert isinstance(screen, ToadConfigWindow)
        assert screen.edited_settings is saved
        screen.show()
        for _ in range(5):
            qt_app.processEvents()
        assert screen._tabs[0].form_manager is not None
        screen.close()
    finally:
        ObjectStateRegistry.unregister(saved.state)


def test_navigation_target_settings_scopes_and_labels() -> None:
    view = SimpleNamespace(
        navigation_context=SimpleNamespace(
            project_path=Checkout(Path("/work/projects/agent-comms"))
        )
    )
    assert NoTarget().settings_target(view) == (GlobalSettingsScope(), "")
    assert FeedTarget().settings_target(view) == (GlobalSettingsScope(), "")
    assert ChannelTarget("#comms").settings_target(view) == (
        ChannelSettingsScope("agent-comms", "#comms"),
        "",
    )
    assert ThreadTarget("toad-qt").settings_target(view) == (
        ThreadSettingsScope("agent-comms", "toad-qt"),
        "",
    )
    assert DirectTarget("comms-a").settings_target(view) == (
        ThreadSettingsScope("agent-comms", "comms-a"),
        "",
    )
    from toad.thread_identity import LocalThreadIdentity, NoThreadIdentity
    assert NoThreadIdentity().navigation_target(ThreadTarget, NoTarget) == NoTarget()
    assert LocalThreadIdentity("toad-qt").navigation_target(ThreadTarget, NoTarget) == ThreadTarget("toad-qt")
    assert GlobalSettingsScope().label == "Global"
    assert ProjectSettingsScope("agent-comms").label == "Project agent-comms"
    assert ChannelSettingsScope("agent-comms", "#comms").label == "Channel #comms"
    assert ThreadSettingsScope("agent-comms", "toad-qt").label == "Thread toad-qt"
    assert SettingsPanel.panel_spec.title == "Settings"

