"""Real widget tests for scroll momentum, touch jitter and wheel reversal."""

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
import http.client
import socket
import threading
import time
from dataclasses import dataclass
import pytest
from agent_comms.acp_extension import TranscriptSnapshotUpdate
from agent_comms.coordination.errors import ReloadRequired, TranscriptChanged
from agent_comms.errors import RouteChangedError
from agent_comms.execution.transcript_sources import LatestPage, Through, UnreadTranscriptCursor
from agent_comms.messaging.display_references import ProjectReferences
from agent_comms.presentation import NoRevision
from agent_comms.transcript.transcript_drafts import NoDraft
from agent_comms.transcript.transcripts import TranscriptPage
from agent_comms.transport.remote_core import (
    ConnectorClosed,
    ConnectorObserverClosed,
    ServiceFailed,
)
from agent_comms.transport.request import ConnectionDropped
from agent_comms.ui_model.observation import NotPublished, ObserverUnattached, Published
from agent_comms.ui_model.observation_wire import ObserverDied
from agent_comms.ui_model.sidebar import SidebarModel
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QWidget
from pyqt_reactive.theming import ColorScheme, StatusColorRole
from yarl import URL
from toad.client.fragments import Shown
from toad.client.application import ACTIVE_PRESENCE
from toad.client.committed_presentation import (
    CommitTranscript,
    FollowTailCommit,
    PreparedAppendCommit,
    PreparedPageCommit,
    RetainViewportCommit,
)
from toad.client.connection import (
    OBSERVATION_FAILURE_REPORT,
    ClosedObservation,
    CoordinationAccess,
    FailedObservation,
    HeldPreviousObservedRoot,
    ObservationRetry,
    RemoteObserving,
    UnselectedRoute,
)
from toad.client.history import WireSource
from toad.client.history_state import TRANSIENT_SOURCE_ERRORS
from toad.client.sidebar_state import FailedSidebarState, SidebarStateMachine
from toad.motion import AnimationClock
from toad.qt.float_layer import QtFloatLayer
from toad.qt.history import HistoryRowDelegate, RowPictures
from toad.qt.transcript_history import QtTranscriptHistory
from toad.qt.window import PRESENCE_TRANSITIONS
from toad.client.history_pager import (
    NEWER_END,
    OLDER_END,
    DirectionalPreparation,
    HistoryPager,
    MovingPreparation,
    PresentationBudget,
    Runway,
)
from toad.client.history_state import (
    LiveTranscript,
    RetiredSourceTranscript,
    UnreadTranscript,
    WorkingTranscript,
)
from toad.client.prepared_pages import PreparedPageSource, SavedHistory
from toad.client.resource_release import ResourceRelease
from toad.core.events import CoordinationObserved
from toad.core.link_context_changed import CoreEventStream
from toad.history_jump import FollowsTail
from toad.transcript_publication import SourcePublicationRequests, TranscriptPublication


def test_qt_jump_to_latest_cancels_active_scroller_momentum(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication([])
    from PySide6.QtWidgets import QScroller
    from toad.qt.history import QtHistoryWindow

    events: list[str] = []

    class _FakeScroller:
        def state(self):
            return QScroller.State.Scrolling

        def stop(self):
            events.append("scroller.stop")

    fake_scroller = _FakeScroller()
    monkeypatch.setattr(QScroller, "scroller", classmethod(lambda cls, _target: fake_scroller))

    class _FakeHeadReveal:
        def cancel(self):
            events.append("head_reveal.cancel")

    from toad.arrivals import AnimatesArrivals

    class _FakeWindow(AnimatesArrivals):
        head_reveal = _FakeHeadReveal()
        glide = None
        _arrived = ("k1",)
        widget_gone = False
        _flinging = True
        _fling_stopped = True
        _overshoot = -42.0
        _travel_origin = 128.0

        def viewport(self):
            return object()

    win = _FakeWindow()
    QtHistoryWindow._stop_scroll_momentum(win)
    assert events == ["head_reveal.cancel", "scroller.stop"]
    assert win._arrived == ()
    assert win._flinging is False
    assert win._fling_stopped is False
    assert win._overshoot == 0.0
    assert win._travel_origin == 0.0


def test_moving_preparation_ignores_touch_jitter_but_flips_on_real_reversal():
    @dataclass
    class TouchWindow:
        presentation_budget: PresentationBudget = PresentationBudget(buffer_viewports=3)
        viewport_rows: int = 1600
        unfilled_rows: int = 0
        animated_travel: float = 0.0
        presenting: bool = True

        def runway(self, _history):
            return Runway(400, 4000)

    lookahead = DirectionalPreparation(TouchWindow())
    lookahead.position = 4000.0

    # User drags UP toward older messages.
    assert lookahead.observe(3600.0)
    assert isinstance(lookahead.demand, MovingPreparation)
    assert lookahead.demand.accepts_result(OLDER_END)

    # 12px capacitive finger jitter downwards during drag: must NOT flip or abort OLDER_END.
    assert lookahead.observe(3612.0)
    assert lookahead.demand.accepts_result(OLDER_END)
    assert lookahead.demand.read_rows(lookahead, None, OLDER_END, lookahead.window.runway(None)) > 0

    # Continued upward drag resets opposite jitter accumulator.
    assert lookahead.observe(3400.0)
    assert lookahead.demand.accepts_result(OLDER_END)

    # Sustained downward drag (> 5% of 1600px = 80px) DOES flip to NEWER_END.
    assert lookahead.observe(3520.0)
    assert lookahead.demand.accepts_result(NEWER_END)
    assert not lookahead.demand.accepts_result(OLDER_END)


def test_tui_wheel_reversal_flips_immediately_on_normal_3_row_step():
    @dataclass
    class TuiWindow:
        presentation_budget: PresentationBudget = PresentationBudget(buffer_viewports=3)
        viewport_rows: int = 20
        unfilled_rows: int = 0
        animated_travel: float = 0.0
        presenting: bool = True

        def runway(self, _history):
            return Runway(10, 100)

    lookahead = DirectionalPreparation(TuiWindow())
    lookahead.position = 100.0
    lookahead.observe(94.0)
    assert lookahead.demand.accepts_result(OLDER_END)

    # 3-row mouse wheel down (>= max(2.0, 20 * 0.05) == 2.0) flips immediately.
    lookahead.observe(97.0)
    assert lookahead.demand.accepts_result(NEWER_END)
