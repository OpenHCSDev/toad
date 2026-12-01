"""Real async test for observation failure recovery."""

from __future__ import annotations
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from agent_comms.coordination.errors import CoordinationReadUnavailable
from agent_comms.transport.remote_core import ConnectorObserverClosed
from PySide6.QtCore import QRect
from PySide6.QtGui import QBrush, QColor, QTextDocument
from PySide6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem, QWidget
from toad.client.fragments import Shown, WireMessage
from toad.client.history import ObservedViewportRequest, RestyledViewportRequest
from toad.client.history_state import LatestReplacementViewportRequest
from toad.key_modes import Standard, VimInsert
from toad.markdown_links import LinkContext
from toad.preferences import DiffSettings
from toad.qt.history import HistoryRowDelegate, QtHistoryWindow, QtJumpBar, RowPictures
from toad.qt.lines import QtLineRenderer
from toad.qt.name_wave import QtSessionTabBar, QtTabWave
from toad.qt.overlay_scrollbar import OverlayScrollBar
from toad.qt.prompt_stack import QtInfoBar
from toad.qt.theme import current_scheme
from toad.qt.virtual_scroll import VirtualRowCanvas
from toad.qt.sidebar_tree import ConversationRows, SidebarItem, TreeItemRows
from ui_theme.clock import AnimationClock
from toad.session_observation import GoalObservation, SessionObservation
from toad.sidebar_placement import BottomSidebarEdge, HeightSidebarEdge


def test_failed_observation_notifications_do_not_crash_on_resume() -> None:
    """Backgrounding Android drops the WebSocket to `FailedObservation`; a `prepare_viewport`
    notification check arriving before reconnect reports the failure once instead of raising
    `ConnectorObserverClosed` out of `self.app.source().core`."""
    from types import SimpleNamespace
    from agent_comms.messaging.message_reference import MessageReference
    from agent_comms.messaging.read_basis import NoDisplaySelection
    from toad.client.connection import ClosedObservation, FailedObservation
    from toad.client.history_notifications import OneHistoryNotifications

    class FakeHistory:
        can_draw_on_screen = True
        notifications_deferred = False
        notification_references = (MessageReference(seq=1, message_id="1-abc"),)

        def notification_identity_for(self, wanted):
            return NoDisplaySelection()

    class FakeView(OneHistoryNotifications):
        def __init__(self, access):
            self.app = SimpleNamespace(coordination_access=access)
            self.message_history = FakeHistory()
            self.failures: list[Exception] = []

        def report_queue_evidence(self) -> None:
            pass

        def run_notification_work(self, work) -> None:
            pass

        def check_notifications_after_refresh(self) -> None:
            pass

        def notifications_failed(self, failure: Exception) -> None:
            self.failures.append(failure)

    error = RuntimeError("ConnectorObserverClosed: remote stream ended")
    access = SimpleNamespace(shows_notifications=lambda _view: False)
    failed = FailedObservation(error=error, selection=SimpleNamespace(), access=access)
    access.observation = failed
    view = FakeView(access)

    view.check_notifications()
    assert view.failures == [error]
    # Repeated viewport checks while still disconnected do not spam notifications_failed.
    view.check_notifications()
    assert view.failures == [error]

    # ClosedObservation silently ignores notification checks during shutdown.
    access.observation = ClosedObservation(access=access)
    view.check_notifications()
    assert view.failures == [error]
