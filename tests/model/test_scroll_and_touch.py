"""Real widget tests for scroll momentum, touch jitter and wheel reversal."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QApplication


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
