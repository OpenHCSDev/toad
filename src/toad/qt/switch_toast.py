"""Qt's tab-switch name flash overlay: `TabSwitchToast` painted over the active conversation
viewport on the window's shared `AnimationClock`."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine

import shiboken6
from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget
from ui_theme.clock import AnimationClock

from toad.client.switch_toast import TabSwitchToast
from toad.motion import TransitionTarget
from toad.qt.widget_animation import WidgetAnimation


class ToastSwell(WidgetAnimation, TransitionTarget):
    """One active tab-name swell on the window's shared `AnimationClock`."""

    def __init__(self, toast: QtSwitchToast, clock: AnimationClock) -> None:
        self.toast = toast
        self.bind_widget(toast, clock)
        self.start_transition(clock, toast.toast_effect)

    def apply_amount(self, amount: float) -> None:
        self.toast.set_amount(amount)

    def land(self) -> None:
        self.toast.land_swell()


class QtSwitchToast(TabSwitchToast, QWidget):
    """Floating, click-through tab name card centred over the active conversation's message
    viewport, swelling in and out smoothly along `TAB_TOAST` at display refresh rate."""

    _PAD_X = 18
    _PAD_Y = 12
    _MARGIN_X = 12
    _RADIUS = 10.0

    def __init__(self, app: QWidget) -> None:
        super().__init__(app)
        self.app = app
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.title = ""
        self._amount: float = 0.0
        self._swell: ToastSwell | None = None
        self._wait_task: asyncio.Task[None] | None = None
        self._target_view: object | None = None
        self.hide()

    def toast_view_shown(self, view: object) -> bool:
        return (
            shiboken6.isValid(self)
            and shiboken6.isValid(view)
            and self.app.workspace_sessions.selected is view
        )

    def schedule_toast_wait(self, coroutine: Coroutine[object, object, None]) -> None:
        self._cancel_wait()
        self._wait_task = asyncio.ensure_future(coroutine)

    def _cancel_wait(self) -> None:
        if self._wait_task is not None and not self._wait_task.done():
            self._wait_task.cancel()
        self._wait_task = None

    def _toast_font(self) -> QFont:
        font = QFont(self.app.font())
        pt = font.pointSizeF()
        font.setPointSizeF((pt * 1.45) if pt > 0 else 16.0)
        font.setBold(True)
        return font

    def _place_over(self, view: object) -> bool:
        if not shiboken6.isValid(self) or not shiboken6.isValid(view):
            return False
        viewport = view.toast_viewport()
        if viewport is None or not shiboken6.isValid(viewport):
            return False
        vp_rect = viewport.rect()
        if vp_rect.width() <= 2 * self._MARGIN_X or vp_rect.height() <= 24:
            return False
        font = self._toast_font()
        metrics = QFontMetrics(font)
        max_width = max(48, vp_rect.width() - 2 * self._MARGIN_X)
        text_width = max(metrics.horizontalAdvance(self.title), metrics.boundingRect(self.title).width()) + 12
        width = min(max_width, text_width + 2 * self._PAD_X)
        height = min(vp_rect.height() - 16, metrics.height() + 2 * self._PAD_Y)
        if width <= 0 or height <= 0:
            return False
        origin = viewport.mapTo(self.app, QPoint(
            vp_rect.x() + (vp_rect.width() - width) // 2,
            vp_rect.y() + (vp_rect.height() - height) // 2,
        ))
        geo = QRect(origin.x(), origin.y(), width, height)
        if self.geometry() != geo:
            self.setGeometry(geo)
        return True

    def show_toast_for(self, view: object, title: str) -> None:
        if not shiboken6.isValid(self) or not self.app.isVisible():
            return
        self.title = title
        self._target_view = view
        if not self._place_over(view):
            self.retire()
            return
        self._stop_swell()
        clock = self.app.animation_clock
        if not clock.enabled:
            self.hide()
            return
        self._amount = 0.0
        self.show()
        self.raise_()
        self._swell = ToastSwell(self, clock)
        self.update()

    def set_amount(self, amount: float) -> None:
        self._amount = amount
        if shiboken6.isValid(self):
            self.update()

    def land_swell(self) -> None:
        self._swell = None
        self._target_view = None
        self._amount = 0.0
        if shiboken6.isValid(self) and self.isVisible():
            self.hide()

    def refit(self) -> None:
        """Re-centre over the active viewport on resize without restarting the swell."""
        if not self.isVisible() or self._target_view is None:
            return
        if not self.toast_view_shown(self._target_view) or not self._place_over(self._target_view):
            self.retire()

    def _stop_swell(self) -> None:
        if self._swell is not None:
            self._swell.animation.stop()
            self._swell = None

    def retire(self) -> None:
        self._cancel_wait()
        self._stop_swell()
        self._target_view = None
        self._amount = 0.0
        if shiboken6.isValid(self) and self.isVisible():
            self.hide()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        if self._amount <= 0.001 or not self.title:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setOpacity(self._amount)
        renderer = self.app.renderer
        bg = QColor(renderer.theme(self.surface_colour))
        bg.setAlpha(235)
        border = QColor(renderer.theme(self.border_colour))
        fg = QColor(renderer.theme(self.foreground_colour))
        rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
        path = QPainterPath()
        path.addRoundedRect(rect, self._RADIUS, self._RADIUS)
        painter.fillPath(path, bg)
        pen = QPen(border, 1.5)
        painter.setPen(pen)
        painter.drawPath(path)
        font = self._toast_font()
        painter.setFont(font)
        painter.setPen(fg)
        inner = self.rect().adjusted(self._PAD_X, 0, -self._PAD_X, 0)
        elided = QFontMetrics(font).elidedText(self.title, Qt.TextElideMode.ElideRight, max(1, inner.width()))
        painter.drawText(inner, Qt.AlignmentFlag.AlignCenter, elided)
        painter.end()
