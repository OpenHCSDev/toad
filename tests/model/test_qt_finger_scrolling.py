"""The application's grant of finger scrolling holds a scroll area once via `QProxyStyle.polish`
with zero application-wide event filter overhead (`toad.qt.finger_scrolling`)."""
from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QListWidget, QScrollArea, QScroller, QScrollerProperties, QWidget

from toad.qt.finger_scrolling import (
    FingerScrollGesture,
    FingerScrolling,
    MouseAndWheel,
    TouchAsMouse,
)


class Grabbed(FingerScrollGesture):
    def __init__(self) -> None:
        self.viewports = []

    def grab(self, viewport) -> None:
        self.viewports.append(viewport)


def test_a_scroll_area_is_held_at_its_polish_via_proxy_style(monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    application = QApplication.instance() or QApplication([])
    gesture = Grabbed()
    granted = FingerScrolling(gesture, application)
    plain, scrolling = QWidget(), QListWidget()
    try:
        granted.polish(plain)
        assert gesture.viewports == []
        granted.polish(scrolling)
        assert gesture.viewports == [scrolling.viewport()]
    finally:
        plain.deleteLater()
        scrolling.deleteLater()
        granted.deleteLater()


def test_touch_attaches_proxy_style_without_app_event_filter():
    styled = []
    base_styles = []
    filtered = []

    class FakeStyle:
        pass

    class FakeGranted:
        def setBaseStyle(self, base):
            base_styles.append(base)

    class FakeApplication:
        def __init__(self):
            self._style = FakeStyle()

        def allWidgets(self):
            return []

        def style(self):
            return self._style

        def setStyle(self, style):
            styled.append(style)

        def installEventFilter(self, flt):
            filtered.append(flt)

    app = FakeApplication()
    marker = FakeGranted()
    MouseAndWheel().attach(app, marker)
    assert styled == []
    assert filtered == []
    TouchAsMouse().attach(app, marker)
    assert base_styles == [app._style]
    assert styled == [marker]
    assert filtered == []


def test_touch_grab_is_idempotent_across_repolish(monkeypatch):
    """Repeated `polish()` calls must keep the same QScroller gesture ID instead of
    unregistering and deleting the active `QFlickGestureRecognizer`."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    application = QApplication.instance() or QApplication([])
    gesture = TouchAsMouse()
    granted = FingerScrolling(gesture, application)
    area = QScrollArea()
    try:
        vp = area.viewport()
        granted.polish(area)
        first = QScroller.grabbedGesture(vp)
        assert first.value > Qt.GestureType.CustomGesture.value
        for _ in range(5):
            granted.polish(area)
            gesture.grab(vp)
            assert QScroller.grabbedGesture(vp) == first
    finally:
        QScroller.ungrabGesture(area.viewport())
        area.deleteLater()
        granted.deleteLater()


def test_a_page_follows_a_finger_after_androids_touch_slop():
    """Qt's own 5 mm left the page still under a moving finger, then jumping to it (Tristan's
    phone, 2026-11-30): 3 mm of drag scrolls it."""
    application = QApplication.instance() or QApplication([])

    class Held:
        def setBaseStyle(self, base):
            pass

        def held(self, widget):
            pass

    class Application:
        def allWidgets(self):
            return []

        def style(self):
            return None

        def setStyle(self, style):
            pass

    def dragged(millimetres: float) -> int:
        rows = QListWidget()
        rows.addItems([f"row {index}" for index in range(400)])
        rows.setVerticalScrollMode(QListWidget.ScrollMode.ScrollPerPixel)
        rows.resize(400, 800)
        rows.show()
        application.processEvents()
        bar, view = rows.verticalScrollBar(), rows.viewport()
        TouchAsMouse().grab(view)
        bar.setValue(2000)
        pixels = round(millimetres / 25.4 * application.primaryScreen().physicalDotsPerInchY())
        QTest.mousePress(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(200, 600))
        for step in range(1, pixels + 1):
            QTest.qWait(8)
            QTest.mouseMove(view, QPoint(200, 600 - step))
        application.processEvents()
        moved = bar.value() - 2000
        QTest.mouseRelease(view, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
                           QPoint(200, 600 - pixels))
        QScroller.scroller(view).stop()
        rows.deleteLater()
        application.processEvents()
        return moved

    QScrollerProperties.unsetDefaultScrollerProperties()
    try:
        assert dragged(3) == 0
        TouchAsMouse().attach(Application(), Held())
        assert dragged(3) > 0
    finally:
        QScrollerProperties.unsetDefaultScrollerProperties()
