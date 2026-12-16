"""Qt's tab-switch name flash overlay: `TabSwitchToast` painted over the active conversation
viewport on the window's shared `AnimationClock`."""

from __future__ import annotations

import asyncio
from collections.abc import Coroutine

import shiboken6
from PySide6.QtCore import QPoint, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QWidget
from ui_theme.clock import AnimationClock

from toad.client.switch_toast import (
    CurrentToastRun,
    NeighborToastRun,
    PlacedToastRun,
    SeparatorToastRun,
    SwitchToastCard,
    TabSwitchToast,
    ToastRunRole,
)
from toad.no_worker import UnitTask
from toad.qt.widget_animation import WidgetTransition


class ToastSwell(WidgetTransition):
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
    _GAP_X = 12
    _GAP_Y = 4
    _MARGIN_X = 12
    _RADIUS = 10.0

    def __init__(self, app: QWidget) -> None:
        super().__init__(app)
        self.app = app
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.card: SwitchToastCard | None = None
        self._placements: tuple[PlacedToastRun, ...] = ()
        self._card_cache: tuple[tuple[int, int, int, float], QImage] | None = None
        self._amount: float = 0.0
        self._swell: ToastSwell | None = None
        self._wait_task: UnitTask | None = None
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

    def _font_for(self, role: type[ToastRunRole]) -> QFont:
        font = QFont(self.app.font())
        pt = font.pointSizeF()
        base = pt if pt > 0 else 11.0
        font.setPointSizeF(base * role.font_scale)
        font.setBold(role.bold)
        return font

    @staticmethod
    def _measure_text(metrics: QFontMetrics, text: str) -> int:
        if not text:
            return 0
        return max(metrics.horizontalAdvance(text), metrics.boundingRect(text).width()) + 10

    def _place_over(self, view: object) -> bool:
        if not shiboken6.isValid(self) or not shiboken6.isValid(view) or self.card is None:
            return False
        viewport = view.toast_viewport()
        if viewport is None or not shiboken6.isValid(viewport):
            return False
        vp_rect = viewport.rect()
        if vp_rect.width() <= 2 * self._MARGIN_X or vp_rect.height() <= 24:
            return False
        cur_metrics = QFontMetrics(self._font_for(CurrentToastRun))
        nb_metrics = QFontMetrics(self._font_for(NeighborToastRun))
        sep_metrics = QFontMetrics(self._font_for(SeparatorToastRun))
        max_width = max(48, vp_rect.width() - 2 * self._MARGIN_X)
        max_height = max(24, vp_rect.height() - 16)
        cfg = self.app.renderer.overlays
        width, height, placements = self.toast_layout().arrange_card(
            self.card,
            max_width=max_width,
            max_height=max_height,
            pad_x=cfg.toast_padding_x,
            pad_y=cfg.toast_padding_y,
            gap_x=self._GAP_X,
            gap_y=self._GAP_Y,
            cur_w=self._measure_text(cur_metrics, self.card.current),
            cur_h=cur_metrics.height(),
            past_w=self._measure_text(nb_metrics, self.card.past.past_text()),
            future_w=self._measure_text(nb_metrics, self.card.future.future_text()),
            neighbor_h=nb_metrics.height(),
            sep_w=max(sep_metrics.horizontalAdvance("‹"), sep_metrics.horizontalAdvance("›")) + 2,
        )
        if width <= 0 or height <= 0:
            return False
        self._placements = placements
        self._card_cache = None
        origin = viewport.mapTo(self.app, QPoint(
            vp_rect.x() + (vp_rect.width() - width) // 2,
            vp_rect.y() + (vp_rect.height() - height) // 2,
        ))
        geo = QRect(origin.x(), origin.y(), width, height)
        if self.geometry() != geo:
            self.setGeometry(geo)
        return True

    def show_toast_for(self, view: object, card: SwitchToastCard) -> None:
        if not shiboken6.isValid(self) or not self.app.isVisible():
            return
        self.card = card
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
        self._card_cache = None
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
        self._card_cache = None
        self._amount = 0.0
        if shiboken6.isValid(self) and self.isVisible():
            self.hide()

    def _card_image(self, dpr: float) -> QImage:
        """Render the toast card once at 1:1 physical pixels so every 120 Hz swell frame
        alpha-blits a cached image instead of rebuilding `QPainterPath`, `QFontMetrics`,
        elided strings, and antialiased glyphs on every tick."""
        renderer = self.app.renderer
        cfg = renderer.overlays
        width = max(1, self.width())
        height = max(1, self.height())
        key = (id(renderer.scheme), width, height, dpr, cfg.toast_radius)
        cached = self._card_cache
        if cached is not None and cached[0] == key:
            return cached[1]
        image = QImage(
            max(1, round(width * dpr)),
            max(1, round(height * dpr)),
            QImage.Format.Format_ARGB32_Premultiplied,
        )
        image.fill(Qt.GlobalColor.transparent)
        drawing = QPainter(image)
        drawing.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if dpr != 1.0:
            drawing.scale(dpr, dpr)
        bg = QColor(renderer.theme(self.surface_colour))
        bg.setAlpha(235)
        border = QColor(renderer.theme(self.border_colour))
        rect = QRectF(0.0, 0.0, float(width), float(height)).adjusted(1.0, 1.0, -1.0, -1.0)
        path = QPainterPath()
        radius = float(cfg.toast_radius)
        path.addRoundedRect(rect, radius, radius)
        drawing.fillPath(path, bg)
        drawing.setPen(QPen(border, 1.5))
        drawing.drawPath(path)
        for run in self._placements:
            font = self._font_for(run.role)
            drawing.setFont(font)
            drawing.setPen(QColor(renderer.theme(run.role.colour)))
            metrics = QFontMetrics(font)
            fitted = run.label.fit(
                max(1, run.width),
                metrics.horizontalAdvance,
                lambda text, w, m=metrics: m.elidedText(text, Qt.TextElideMode.ElideRight, w),
            )
            drawing.drawText(QRect(run.x, run.y, run.width, run.height), Qt.AlignmentFlag.AlignCenter, fitted)
        drawing.end()
        self._card_cache = (key, image)
        return image

    def paintEvent(self, event) -> None:  # type: ignore[override]
        if self._amount <= 0.001 or not self._placements:
            return
        painter = QPainter(self)
        dpr = painter.device().devicePixelRatioF()
        image = self._card_image(dpr)
        painter.setOpacity(self._amount)
        if dpr != 1.0:
            painter.scale(1.0 / dpr, 1.0 / dpr)
        painter.drawImage(0, 0, image)
        painter.end()
