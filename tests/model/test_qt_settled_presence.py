"""States announced in the reverse of their order leave the app in the state it is in."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt

from toad.client.application import ACTIVE_PRESENCE, SUSPENDED_PRESENCE
from pyqt_reactive.android import runtime as application_state
from toad.qt.window import QtToadApp

State = Qt.ApplicationState


class App:
    """What the presence states ask of the application."""

    application_state_changed = QtToadApp.application_state_changed

    def __init__(self) -> None:
        self._presence = ACTIVE_PRESENCE
        self.paused = False
        self.resumed = 0
        self.application = SimpleNamespace(backgrounded=lambda: None)
        self.coordination_access = SimpleNamespace(
            resume=self.resume, focus_returned=lambda: None)
        self.workspace_sessions = SimpleNamespace(selected=SimpleNamespace(reload=lambda: None))

    def resume(self) -> None:
        self.resumed += 1

    def set_animations_paused(self, paused: bool) -> None:
        self.paused = paused


@pytest.fixture
def current(monkeypatch):
    held = SimpleNamespace(state=State.ApplicationActive)
    monkeypatch.setattr(application_state, "QApplication", SimpleNamespace(applicationState=lambda: held.state))
    return held


def announce(app: App, current, *states: State, then: State | None = None) -> None:
    for state in states:
        current.state = then or state
        app.application_state_changed(state)


def test_the_phones_reversed_announcements_leave_the_app_active_and_reconnected(current):
    app = App()
    announce(app, current, State.ApplicationActive, State.ApplicationSuspended, State.ApplicationInactive,
             then=State.ApplicationActive)
    assert app._presence is ACTIVE_PRESENCE and not app.paused
    assert app.resumed == 1, "the suspension happened, so the connection resumes once"


def test_announcements_in_order_suspend_and_resume_as_before(current):
    app = App()
    announce(app, current, State.ApplicationInactive, State.ApplicationSuspended)
    assert app._presence is SUSPENDED_PRESENCE and app.paused and not app.resumed
    announce(app, current, State.ApplicationInactive)
    assert app._presence is SUSPENDED_PRESENCE and app.paused
    announce(app, current, State.ApplicationActive)
    assert app._presence is ACTIVE_PRESENCE and not app.paused and app.resumed == 1


def test_settled_states_names_one_state_once(current):
    assert application_state.settled_states(State.ApplicationActive) == (State.ApplicationActive,)
    assert application_state.settled_states(State.ApplicationSuspended) == (
        State.ApplicationSuspended, State.ApplicationActive)
