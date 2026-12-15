"""What floats over Qt's pages: the waits the reader is told about and the latest notices.

Textual floats both over the screen: its toasts, and the loading widget it lays over a
widget that is loading. Qt draws them here, in one layer that is a child of the window
(never a window of its own: a new native window on Android deadlocks the accessibility
bridge against its EGL surface). Nothing in it takes part in the page's layout, so a notice
or a wait never moves the content under it.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QFrame, QLabel, QSizePolicy, QVBoxLayout, QWidget
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.theming import ColorScheme, StatusColorRole
from pyqt_reactive.widgets.status_line import NoticeLine
from ui_theme.clock import AnimationClock
from ui_theme.scheme import RuleColour

from toad.client.pending import PendingWork, ShowsPending
from toad.client.theme_tones import FloatSurfaceTones
from toad.qt.activity import ActivitySweep
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap
from toad.qt.qt_types import single_shot_timer, vbox


class QtPendingIndicator(ShowsPending, QWidget, metaclass=PyQtWidgetMeta):
    """The work the reader waits on, in words, with Toad's activity sweep under them so the
    reader sees the UI is alive. Hidden until the shared delay passes; cleared when the last
    work it shows ends."""

    def __init__(self, renderer: QtLineRenderer, clock: AnimationClock,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.waiting: list[type[PendingWork]] = []
        layout = vbox(self, margins=(UiGap.dialog, UiGap.tight, UiGap.dialog, UiGap.tight), spacing=UiGap.tight)
        self.label = QLabel(self)
        self.label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.label.setWordWrap(True)
        layout.addWidget(self.label)
        self.sweep = ActivitySweep(renderer, clock)
        self.sweep.setParent(self)
        layout.addWidget(self.sweep)
        self.hide()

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

    def __init__(self, scheme: ColorScheme, background_hex: str, border_rgba: str, text: str,
                 role: StatusColorRole, seconds: float, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.text = text
        self.setObjectName("notice")
        self.setStyleSheet(
            f"#notice {{ background: {background_hex}; border: 1px solid {border_rgba};"
            f" border-left: 3px solid {role.color_hex(scheme)}; border-radius: 4px; }}")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.frame, UiGap.normal, UiGap.frame, UiGap.normal)
        line = NoticeLine(scheme)
        line.setParent(self)
        line.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        policy = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        policy.setHeightForWidth(True)
        line.setSizePolicy(policy)
        line.show_status(text, role)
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


class QtFloatLayer(ShowsPending, QWidget, metaclass=PyQtWidgetMeta):
    """The window's floating layer: notices stacked newest last, then the wait the reader
    is on, over the top of the pages. It follows the window's size and sits above every
    page; empty, it is hidden so it takes no taps. The waits it shows are the operations
    the host runs (`PendingWork.for_operation`)."""

    #: The most notices shown at once; an older one gives way to a newer one.
    MOST = 3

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
        self.pending.setAutoFillBackground(True)
        layout.addWidget(self.pending)
        self.follow_scheme(scheme)
        self.hide()

    def follow_scheme(self, scheme: ColorScheme) -> None:
        """Draw what floats in `scheme` from now on; a notice already shown keeps its colours
        until it goes."""
        self.scheme = scheme
        float_bg = self.renderer.theme(FloatSurfaceTones.background_tone)
        border_rgba = self.renderer.theme_rgba(RuleColour, 115)
        self.pending.setStyleSheet(f"background: {float_bg}; border: 1px solid {border_rgba}; border-radius: 4px;")

    def _notice_cards(self) -> list[QtNoticeCard]:
        """Direct child notice cards in insertion order, without touching ``QLayout.itemAt``
        (which creates non-``QObject`` ``QWidgetItem`` wrappers that outlive C++ teardown)."""
        return self.findChildren(QtNoticeCard, options=Qt.FindChildOption.FindDirectChildrenOnly)

    def post(self, text: str, role: StatusColorRole, seconds: float) -> None:
        cards = self._notice_cards()
        for stale in cards[: max(0, len(cards) - self.MOST + 1)]:
            self.notices.removeWidget(stale)
            stale.setParent(None)
            stale.deleteLater()
        float_bg = self.renderer.theme(FloatSurfaceTones.background_tone)
        border_rgba = self.renderer.theme_rgba(RuleColour, 115)
        card = QtNoticeCard(self.scheme, float_bg, border_rgba, text, role, seconds, self)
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
