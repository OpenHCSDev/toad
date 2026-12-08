"""Every Qt scroll area scrolls by finger: one application-level owner of QScroller's grab.

Qt widgets on Android scroll only by their scroll bar unless a QScroller holds the
viewport. Toad held it per class (pyqt-reactive's `TouchScrolled` on the history window
and the sidebar tree), so the settings pages, the view-settings picker, the keymap table,
the transfer and goal dialogs, the welcome lists, dropdown popups and the composer scrolled
only by their bar. Here the application grants the grab once, to every scroll area as Qt
polishes it, so a scroll area added later scrolls by finger without opting in.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QAbstractScrollArea, QApplication, QProxyStyle, QScroller, QScrollerProperties, QWidget


class FingerScrollGesture(ABC):
    """What a drag on a scroll area's viewport means on this platform."""

    @abstractmethod
    def grab(self, viewport: QWidget, on_motion: Callable[[int, bool], None]) -> None:
        """Make a drag on ``viewport`` scroll it, if this platform's drags should."""

    def attach(self, application: QApplication, granted: FingerScrolling) -> None:
        """Install the proxy style so Qt's C++ polish hook grabs every new scroll area once
        at creation, with zero per-event Python filter overhead."""
        for widget in application.allWidgets():
            granted.held(widget)
        granted.setBaseStyle(application.style())
        application.setStyle(granted)

    @staticmethod
    def of_platform() -> FingerScrollGesture:
        """Android delivers a finger as a mouse Qt synthesizes from the touch, so a drag is a
        finger and scrolls kinetically; a desktop's drag is a mouse selecting text or
        dragging rows, and its wheel and scroll bars scroll."""
        return TouchAsMouse() if QGuiApplication.platformName() == "android" else MouseAndWheel()


class TouchAsMouse(FingerScrollGesture):
    """A drag scrolls with momentum. QScroller holds a press back until it is clearly not a
    drag, then delivers it, so a tap still presses the row or button under the finger."""

    START = 8 / 160 * 0.0254
    """How far, in metres, a finger moves before the page follows it: Android's touch slop, 8 dp
    (1.3 mm). Qt's own 5 mm left the page still under a moving finger and then jumping to it
    (Tristan's phone, 2026-11-30)."""

    MAX_VELOCITY = 2.8
    """Peak kinetic fling speed in m/s. Qt's default 0.5 m/s caps a 430 dpi phone at ~3.5
    viewports/s; 2.8 m/s matches native Android OverScroller fast flicks."""

    DECELERATION = 0.22
    """Kinetic deceleration in m/s² so fast flicks travel smoothly without crawling."""

    DRAG_VELOCITY_SMOOTHING = 0.45
    """Blend factor for launch velocity (Qt's 0.8 lags quick thumb flicks)."""

    ACCELERATING_FLICK_SPEEDUP = 4.0
    """Multiplier when rapid consecutive flicks compound in the same direction."""

    MOUSE_PRESS_DELAY = 0.12
    """Seconds QScroller waits before forwarding an unmoved press as a tap (Qt default 0.25s)."""

    def attach(self, application: QApplication, granted: FingerScrolling) -> None:
        # A scroller takes the default properties when it is made, so they go first.
        properties = QScrollerProperties()
        metric = QScrollerProperties.ScrollMetric
        properties.setScrollMetric(metric.DragStartDistance, self.START)
        properties.setScrollMetric(metric.MaximumVelocity, self.MAX_VELOCITY)
        properties.setScrollMetric(metric.DecelerationFactor, self.DECELERATION)
        properties.setScrollMetric(metric.DragVelocitySmoothingFactor, self.DRAG_VELOCITY_SMOOTHING)
        properties.setScrollMetric(metric.AcceleratingFlickSpeedupFactor, self.ACCELERATING_FLICK_SPEEDUP)
        properties.setScrollMetric(metric.MousePressEventDelay, self.MOUSE_PRESS_DELAY)
        QScrollerProperties.setDefaultScrollerProperties(properties)
        super().attach(application, granted)

    def grab(self, viewport: QWidget, on_motion: Callable[[int, bool], None]) -> None:
        """Grab once per viewport: calling `QScroller.grabGesture` again unregisters and
        deletes the live `QFlickGestureRecognizer`, leaving `QGestureManager::getState`
        with a dangling recognizer pointer when a widget repolishes during gesture delivery."""
        if QScroller.grabbedGesture(viewport).value <= Qt.GestureType.CustomGesture.value:
            QScroller.grabGesture(viewport, QScroller.ScrollerGestureType.LeftMouseButtonGesture)
            source_id = id(viewport)
            scroller = QScroller.scroller(viewport)
            scroller.stateChanged.connect(
                lambda state, sid=source_id: on_motion(
                    sid, state in (QScroller.State.Dragging, QScroller.State.Scrolling)
                )
            )
            viewport.destroyed.connect(lambda *_, sid=source_id: on_motion(sid, False))


class MouseAndWheel(FingerScrollGesture):
    """A drag is the mouse's own: it selects text in a field or moves a row. Holding it for
    scrolling would stop a form's text from being selected by dragging across it."""

    def grab(self, viewport: QWidget, on_motion: Callable[[int, bool], None]) -> None:
        pass

    def attach(self, application: QApplication, granted: FingerScrolling) -> None:
        pass


class FingerScrolling(QProxyStyle):
    """The application's one grant of finger scrolling: every `QAbstractScrollArea` (item
    views, text edits, scroll areas, a dropdown's popup list) is held once as Qt's style
    polishes it — zero application-wide `eventFilter` calls on timers, paints or scrolls."""

    def __init__(self, gesture: FingerScrollGesture, application: QApplication) -> None:
        super().__init__()
        self.setParent(application)
        self.gesture = gesture
        self._scroll_motion_listeners: list[Callable[[int, bool], None]] = []

    def bind_scroll_motion(self, listener: Callable[[int, bool], None]) -> None:
        """Subscribe ``listener(source_id, moving)`` to every finger scroller's motion state."""
        if listener not in self._scroll_motion_listeners:
            self._scroll_motion_listeners.append(listener)

    def notify_scroll_motion(self, source_id: int, moving: bool) -> None:
        for listener in self._scroll_motion_listeners:
            listener(source_id, moving)

    @classmethod
    def install(cls, application: QApplication, gesture: FingerScrollGesture) -> FingerScrolling:
        """The application's grant; the first install's gesture holds for the process, so a
        drive can choose the phone's gesture before the client opens."""
        if isinstance(application.style(), cls):
            return application.style()
        held = application.findChild(cls)
        if held is not None:
            return held
        granted = cls(gesture, application)
        gesture.attach(application, granted)
        return granted

    def held(self, widget: QObject) -> None:
        if isinstance(widget, QAbstractScrollArea):
            self.gesture.grab(widget.viewport(), self.notify_scroll_motion)

    def polish(self, arg) -> None:  # type: ignore[override]
        self.held(arg)
        super().polish(arg)
