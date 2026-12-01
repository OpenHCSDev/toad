"""An agent session's advertised settings in the Qt client's sidebar, as the TUI's Session
settings page: what the agent offers is drawn as a form, and a pick reaches the agent through
its own selection, after which the page shows what the agent now reports."""

import asyncio
import json
import sys

from PySide6.QtWidgets import QComboBox
from pyqt_reactive.forms.parameter_form_manager import ParameterFormManager

from agent_comms.projects.checkouts import Checkout
from toad.client.session_settings import SessionSettingsPanel
from tools.qt_drive import PROJECT, Scenario, main, until


class SessionSettingsScenario(Scenario):
    summary = "an agent session's Session settings page draws the agent's offer and a pick reaches the agent"

    def page_widget(self):
        menu = self.app.thread_pane.menu
        return menu.entries[menu.picker.currentIndex()].widget

    def model_box(self) -> QComboBox | None:
        form = self.page_widget()._form
        if form is None:
            return None
        boxes = [widget for manager in (form, *form.findChildren(ParameterFormManager))
                 for widget in manager.widgets.values() if isinstance(widget, QComboBox)]
        return boxes[0] if boxes else None

    def picks(self, project) -> list[dict]:
        wire = project / "completion-wire.jsonl"
        if not wire.exists():
            return []
        return [fact for fact in map(json.loads, wire.read_text().splitlines()) if "config_id" in fact]

    async def run(self) -> None:
        sys.path.insert(0, str(PROJECT / "tests"))
        from support.agents import peer
        from toad.launch_binding import AgentAttached
        from toad.qt.acp_tab import QtAcpSessionView

        project = self.out / "project"
        project.mkdir(exist_ok=True)
        app = self.app
        app.resize(1200, 900)
        await app.session_navigation.start_agent_session(AgentAttached(peer("completion")), Checkout(project))
        await until(lambda: isinstance(self.page, QtAcpSessionView), "agent session tab")
        view = self.page
        await until(lambda: view.agent_binding.ready, "agent ready", tenths=600)
        await until(lambda: view.agent_binding.configuration.model.current == "local/first", "the advertised model")

        app.thread_side.toggle_pane()
        await asyncio.sleep(1.0)
        menu = app.thread_pane.menu
        titles = [entry.spec.title for entry in menu.entries]
        index = next((i for i, entry in enumerate(menu.entries)
                      if entry.identity == SessionSettingsPanel.panel_identity), None)
        assert index is not None, f"no Session settings page among {titles}"
        menu.picker.setCurrentIndex(index)
        await until(lambda: self.model_box() is not None, "the session form's model choice")
        box = self.model_box()
        assert box.currentText() == "Local first", f"the model choice shows {box.currentText()!r}"

        box.setCurrentIndex(box.findText("Local second"))
        await until(lambda: self.picks(project), "the pick reaching the agent", tenths=150)
        picks = self.picks(project)
        assert picks[-1] == {"config_id": "model", "value": "local/second"}, picks
        await until(lambda: self.model_box() is not None and self.model_box().currentText() == "Local second",
                    "the page showing the model the agent now reports")
        self.report("done", picks=picks, titles=titles)


if __name__ == "__main__":
    main(sys.argv)
