"""What floats over Qt's pages: the waits the reader is told about and the latest notices.

Textual floats both over the screen: its toasts, and the loading widget it lays over a
widget that is loading. Qt draws them here, in one layer that is a child of the window
(never a window of its own: a new native window on Android deadlocks the accessibility
bridge against its EGL surface). Nothing in it takes part in the page's layout, so a notice
or a wait never moves the content under it.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.theming import ColorScheme, StatusColorRole
from pyqt_reactive.widgets.status_line import NoticeLine
from toad.client.prompt_stack import SweepEffect
from toad.qt.widget_animation import WidgetAnimation
from ui_theme.clock import Animation, AnimationClock

from toad.client.pending import PendingWork, ShowsPending
from toad.client.theme_tones import FloatSurfaceTones
from toad.qt.lines import QtLineRenderer
from pyqt_reactive.widgets.layout_metrics import UiGap
from toad.qt.qt_types import single_shot_timer, vbox
from ui_theme.effects import Ribbon
from ui_theme.scheme import BackgroundColour


class ActivitySweep(SweepEffect, WidgetAnimation, QWidget):
    """The shared activity ribbon painted by Qt.

    ``ACTIVITY_SWEEP`` owns its cadence and every frame's position, width, taper and
    palette, exactly as it does for Textual's ``AboveThrobber``.  Qt contributes only
    the native paint.  An indeterminate ``QProgressBar`` used to replace that frame with
    a platform-style chunk: it both looked different and drove Android's whole Widgets
    backing store continuously.
    """

    def __init__(self, renderer: QtLineRenderer, clock: AnimationClock) -> None:
        super().__init__()
        self.renderer = renderer
        self.working = False
        self.animation: Animation[Ribbon] | None = None
        self.clock = clock
        self._scheme_rgb_cache: tuple[object, object, QColor, dict[type, object]] | None = None
        self.setFixedHeight(self.fontMetrics().lineSpacing())
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        WidgetAnimation.bind_widget(self, self, clock)
        renderer.themed(self, self.update)

    def _scheme_colours(self):
        scheme = self.renderer.scheme
        cached = self._scheme_rgb_cache
        if cached is not None and cached[0] is scheme:
            return cached[1], cached[2], cached[3]
        bg = BackgroundColour.rgb(scheme)
        bg_qcolor = QColor(bg.hex)
        stops_map: dict[type, object] = {}
        self._scheme_rgb_cache = (scheme, bg, bg_qcolor, stops_map)
        return bg, bg_qcolor, stops_map

    def sweep(self, working: bool) -> None:
        if working == self.working:
            return
        self.working = working
        if working:
            self.animation = self.animation or self.clock.start(self.effect, self)
        elif self.animation is not None:
            self.animation.stop()
            self.animation = None
        self.update()

    def repaint(self) -> None:
        """A shared clock tick invalidates this strip; Qt schedules its native paint."""
        self.update()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        background, bg_qcolor, stops_map = self._scheme_colours()
        painter.fillRect(event.rect(), bg_qcolor)
        if self.animation is None:
            return
        frame = self.animation.frame()
        gradient = QLinearGradient(0, 0, self.width(), 0)
        # Qt interpolates linear stops natively in C++. Sampling the taper boundaries and
        # each palette stop (2*N stops instead of 8*N) preserves the exact ribbon shape
        # while cutting 120 Hz Python color blending by 4x.
        scheme = self.renderer.scheme
        steps = 2 * len(frame.stops)
        span = frame.end - frame.start
        positions = {0.0, 1.0}
        positions.update(frame.start + span * step / steps for step in range(steps + 1))
        for position in sorted(max(0.0, min(1.0, place)) for place in positions):
            start, end, amount, height = frame.sample(position)
            if height <= 0.0:
                gradient.setColorAt(position, bg_qcolor)
                continue
            start_rgb = stops_map.get(start)
            if start_rgb is None:
                start_rgb = stops_map[start] = start.rgb(scheme)
            end_rgb = stops_map.get(end)
            if end_rgb is None:
                end_rgb = stops_map[end] = end.rgb(scheme)
            ink = start_rgb.blend(end_rgb, amount)
            colour = background.blend(ink, height)
            gradient.setColorAt(position, QColor(colour.red, colour.green, colour.blue))
        painter.fillRect(self.rect(), gradient)


class QtShowsPendingWidget(ShowsPending, QWidget, metaclass=PyQtWidgetMeta):
    """Composes ShowsPending, QWidget."""


class QtPendingIndicator(QtShowsPendingWidget):
    """The work the reader waits on, in words, with Toad's activity sweep under them so the
    reader sees the UI is alive. Hidden until the shared delay passes; cleared when the last
    work it shows ends."""

    def __init__(self, renderer: QtLineRenderer, clock: AnimationClock,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._renderer = renderer
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("pending")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.waiting: list[type[PendingWork]] = []
        layout = vbox(self, margins=(UiGap.dialog, UiGap.tight, UiGap.dialog, UiGap.tight), spacing=UiGap.tight)
        self.label = QLabel(self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        self.sweep = ActivitySweep(renderer, clock)
        self.sweep.setParent(self)
        layout.addWidget(self.sweep)
        renderer.themed(self, self._paint_theme)
        self.hide()

    def _paint_theme(self) -> None:
        float_bg = self._renderer.theme(FloatSurfaceTones.background_tone)
        self._renderer.apply_sheet(self, self._renderer.pending_card_sheet(float_bg))

    def show_pending(self, work: type[PendingWork]) -> None:
        self.waiting.append(work)
        self.label.setText(work.label)
        self.sweep.sweep(True)
        self.show()
        self.raise_()

    def clear_pending(self, work: type[PendingWork]) -> None:
        if work in self.waiting:
            self.waiting.remove(work)
        if self.waiting:
            self.label.setText(self.waiting[-1].label)
            return
        self.sweep.sweep(False)
        self.hide()


class QtNoticeCard(QFrame):
    """One notice floating over the page, in its severity's colour, put away after the
    host's notice seconds or by a tap, as a Textual toast is."""

    def __init__(self, scheme: ColorScheme, renderer: QtLineRenderer, background_hex: str,
                 text: str, role: StatusColorRole, seconds: float, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.text = text
        self.setObjectName("notice")
        self.setStyleSheet(renderer.notice_card_sheet(background_hex, role.color_hex(scheme)))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.frame, UiGap.normal, UiGap.frame, UiGap.normal)
        line = NoticeLine(scheme)
        line.setParent(self)
        line.setAutoFillBackground(False)
        line.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        line.setSizePolicy(policy)
        line.show_status(text, role)
        line.setStyleSheet(f"color: {role.color_hex(scheme)}; background: transparent; border: none;")
        layout.addWidget(line)
        card_policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        card_policy.setHeightForWidth(True)
        self.setSizePolicy(card_policy)
        self.expiry = single_shot_timer(self.dismiss, parent=self)
        self.expiry.start(int(seconds * 1000))

    def dismiss(self) -> None:
        self.expiry.stop()
        self.hide()
        self.deleteLater()
        if (layer := self.parentWidget()) is not None:
            layer.follow_content()

    def mousePressEvent(self, event) -> None:  # noqa: N802 - Qt virtual method name
        self.dismiss()


class QtFloatLayer(QtShowsPendingWidget):
    """The window's floating layer: notices stacked newest last, then the wait the reader
    is on, over the top of the pages. It follows the window's size and sits above every
    page; empty, it is hidden so it takes no taps. The waits it shows are the operations
    the host runs (`PendingWork.for_operation`)."""

    def __init__(self, scheme: ColorScheme, renderer: QtLineRenderer,
                 clock: AnimationClock, window: QWidget) -> None:
        super().__init__(window)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.scheme = scheme
        self.renderer = renderer
        self.notices = QVBoxLayout()
        self.notices.setSpacing(UiGap.tight)
        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.tight)
        layout.addLayout(self.notices)
        self.pending = QtPendingIndicator(renderer, clock, self)
        layout.addWidget(self.pending)
        self.hide()

    def follow_scheme(self, scheme: ColorScheme) -> None:
        """Draw future notices in `scheme`."""
        self.scheme = scheme

    def _notice_cards(self) -> list[QtNoticeCard]:
        """Direct child notice cards in insertion order, without touching ``QLayout.itemAt``
        (which creates non-``QObject`` ``QWidgetItem`` wrappers that outlive C++ teardown)."""
        return self.findChildren(QtNoticeCard, options=Qt.FindChildOption.FindDirectChildrenOnly)

    def post(self, text: str, role: StatusColorRole, seconds: float) -> None:
        cards = self._notice_cards()
        limit = self.renderer.overlays.max_notices
        for stale in cards[: max(0, len(cards) - limit + 1)]:
            self.notices.removeWidget(stale)
            stale.setParent(None)
            stale.deleteLater()
        float_bg = self.renderer.theme(FloatSurfaceTones.background_tone)
        card = QtNoticeCard(self.scheme, self.renderer, float_bg, text, role, seconds, self)
        card.destroyed.connect(self.follow_content)
        self.notices.addWidget(card)
        card.show()
        self.follow_content()

    def shown_notices(self) -> tuple[str, ...]:
        """The notices the reader can see now, oldest first."""
        return tuple(card.text for card in self._notice_cards() if not card.isHidden())

    def show_pending(self, work: type[PendingWork]) -> None:
        self.pending.show_pending(work)
        self.follow_content()

    def clear_pending(self, work: type[PendingWork]) -> None:
        self.pending.clear_pending(work)
        self.follow_content()

    def follow_content(self, *_destroyed: object) -> None:
        """Shown while it holds a notice or a wait, sized to them, over the window's top."""
        holding = any(
            not card.isHidden() for card in self._notice_cards()
        ) or not self.pending.isHidden()
        if not holding:
            self.hide()
            return
        self.show()
        self.place()
        self.raise_()

    def place(self) -> None:
        window = self.parentWidget()
        margins = window.contentsMargins()
        width = max(1, window.width() - margins.left() - margins.right())
        self.setFixedWidth(width)
        layout = self.layout()
        layout.invalidate()
        layout.activate()
        height = layout.totalHeightForWidth(width)
        if height <= 0:
            height = self.sizeHint().height()
        self.resize(width, max(1, height))
        self.move(margins.left(), margins.top())
        layout.activate()
