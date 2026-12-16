"""Qt counterparts of Textual's queue widgets: the clickable queue summary,
the delivery-controls strip shown while Enter queues, and the queue inspection
dialog. State comes from the same ``view.queue_source`` + ``view.submissions``
that Textual reads — Qt just paints and binds."""

from __future__ import annotations

import asyncio
from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QLabel,
    QWidget,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.fitted_text import WrappedText

from toad.client.line_blocks import FailureRole, MutedRole
from toad.client.prompt_composer import PromptComposer
from toad.client.queue_inspection import QueueDeliveryControls, QueueInspectionOwner
from toad.conversation_submission import ConversationSubmissions
from toad.qt.lines import QtLineRenderer
from toad.widget_contracts import ActivatesContract
from toad.qt.metrics import UiGap
from toad.motion import ROW_REVEAL
from toad.qt.widget_animation import WidgetTransition
from toad.qt.presented_window import PresentedWindow
from toad.qt.scrolled_page import QtScrolledPage
from toad.qt.tap_flash import TapFlashControl
from toad.qt.qt_types import hbox, vbox, wrapped_label

# Qt's QWIDGETSIZE_MAX, which PySide does not export: no maximum height.
QWIDGETSIZE_MAX = (1 << 24) - 1


class QtActivatedText(TapFlashControl, ActivatesContract, WrappedText):
    """Muted text a press activates (Textual's ``Activates`` + ``SecondaryText``); it wraps
    and flashes inverted on tap through `TapFlashControl`."""

    def __init__(self, composer: PromptComposer, text: str = "") -> None:
        super().__init__(text)
        self.composer = composer
        self.bind_tap_ink(composer.renderer, MutedRole.colour, left_align=True)
        composer.renderer.bind_role_color(self, MutedRole)

    def tap_flash_text_flags(self) -> int:
        return int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWordWrap)

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.flash_tap()
            self.activate()
        else:
            super().mousePressEvent(event)


class QtSendNow(QtActivatedText):
    """Textual's ``SendNow``: a press runs the composer's `submit_now`, as Ctrl+Enter does."""

    def activate(self) -> None:
        self.composer.submit_now()


class RowRest:
    """A row under the composer standing at its own height: it ends as it shows now, it is not
    closing, and a new reveal has nothing running to turn around. `RowReveal` is the member
    whose height moves."""

    def ends_shown(self, row: QWidget) -> bool:
        return not row.isHidden()

    def closing(self) -> bool:
        return False

    def turn_around(self) -> None:
        """Nothing runs: a new reveal starts from the height the row stands at."""


ROW_REST = RowRest()


class RowReveal(RowRest, WidgetTransition):
    """One row under the composer opening or closing its height on the app's clock
    (`ROW_REVEAL`), so the history above it moves smoothly rather than by the row's height in
    one frame. It runs from the height the row has now: a summary that empties and fills again
    (one delivered, the next queued) turns around where it is instead of hiding and showing,
    and one that wraps to more or fewer lines grows or shrinks to them (`resized`)."""

    def __init__(self, row: QWidget, clock, opening: bool) -> None:
        self.row, self.opening = row, opening
        self.bind_widget(row, clock)
        self.start = 0 if row.isHidden() else row.height()
        if opening and row.isHidden():
            row.setFixedHeight(0)
            row.show()
        self.start_transition(clock, ROW_REVEAL)

    def ends_shown(self, row: QWidget) -> bool:
        return self.opening

    def closing(self) -> bool:
        return not self.opening

    def turn_around(self) -> None:
        self.animation.stop()  # The new reveal starts where this one is.

    @classmethod
    def toggle(cls, row: QWidget, wanted: bool, composer: PromptComposer) -> None:
        """Show or hide `row` as the shared queue state says, moving only when that changes."""
        if row.reveal.ends_shown(row) == wanted:
            return
        row.reveal.turn_around()
        clock = composer.host.app.animation_clock
        if clock.enabled and composer.isVisible():
            row.reveal = cls(row, clock, wanted)
        else:  # Motion off, or nobody watching: the row is where it is going.
            row.reveal = ROW_REST
            row.setMinimumHeight(0)
            row.setMaximumHeight(QWIDGETSIZE_MAX)
            row.setVisible(wanted)

    @staticmethod
    def _animates_in(composer: PromptComposer) -> bool:
        return composer.host.app.animation_clock.enabled and composer.isVisible()

    @classmethod
    def resized(cls, row: QWidget, before: int, composer: PromptComposer) -> None:
        """A shown row whose contents changed its height moves from `before`, the height it
        showed, to its new one; a reveal already running turns toward the new height there."""
        if not cls._animates_in(composer) or row.isHidden() or row.reveal.closing():
            return  # A closing row closes; a hidden or unwatched one has nothing to move.
        if cls.height_of(row) == before:
            return
        clock = composer.host.app.animation_clock
        row.reveal.turn_around()  # Turned around from the height it has reached.
        row.setFixedHeight(before)  # Held where it was: a layout would take the new height at once.
        row.reveal = cls(row, clock, True)

    @staticmethod
    def height_of(row: QWidget) -> int:
        """The height the row's contents take at its width: a wrapped label's lines."""
        if row.hasHeightForWidth() and row.width() > 0:
            return row.heightForWidth(row.width())
        return row.sizeHint().height()

    def apply_amount(self, amount: float) -> None:
        end = self.height_of(self.row) if self.opening else 0
        self.row.setFixedHeight(round(self.start + (end - self.start) * amount))

    def land(self) -> None:
        self.row.reveal = ROW_REST
        self.row.setMinimumHeight(0)
        self.row.setMaximumHeight(QWIDGETSIZE_MAX)
        self.row.setVisible(self.opening)


class QtOpensQueue(QtActivatedText):
    """Muted text that opens the queue inspection when pressed, hidden until it has words:
    the summary strip and the info bar's held count."""

    def __init__(self, composer: PromptComposer) -> None:
        super().__init__(composer)
        self.setToolTip("Show queued messages and delivery status.")
        self.hide()

    def activate(self) -> None:
        """What the shared ``ActivatesContract`` calls: open the queue menu."""
        self.composer.open_queue_menu()


class QtQueueSummary(QtOpensQueue):
    """The queue summary; a press opens the queue inspection, as Textual's ``QueueSummary``.

    It wraps as Textual's ``AutoHeight`` summary does, to the same most lines
    (`PromptComposer.queue_summary_lines`). Its height opens, closes and follows its lines
    through `RowReveal`: at phone width "Submitting (1): …" and "Delivery (4 visible
    messages): …" wrap to different line counts, and each send popped the history above by a
    line and back in one frame. Without the cap every longer preview grew the strip again, and
    every frame of that growth resized and repainted the history above."""

    def __init__(self, composer: PromptComposer) -> None:
        super().__init__(composer)
        self.setContentsMargins(UiGap.frame, 0, UiGap.frame, 0)
        self.reveal: RowRest = ROW_REST

    def heightForWidth(self, width: int) -> int:  # noqa: N802 - Qt virtual method name
        margins = self.contentsMargins()
        max_lines = self.composer.settings.ui.input.queue_summary_lines
        most = max_lines * self.fontMetrics().lineSpacing() + margins.top() + margins.bottom()
        return min(super().heightForWidth(width), most)

    def refresh(self, text: str) -> None:
        if text and text != self.text():  # A closing summary keeps its last words while it closes.
            before = self.height()
            self.setText(text)
            RowReveal.resized(self, before, self.composer)
        RowReveal.toggle(self, bool(text), self.composer)


class QtQueueHint(QtOpensQueue):
    """Textual's ``QueueHint``: the held count in the info bar while the delivery preview is
    off. The info bar keeps room while this hint has content; a press opens the queue
    inspection, as the summary's does."""

    def refresh(self, text: str) -> None:
        if text != self.text():
            self.setText(text)
        wanted = bool(text)
        if self.isHidden() == wanted:
            self.setVisible(wanted)


class QtDeliveryControls(QueueDeliveryControls, QWidget, metaclass=PyQtWidgetMeta):
    """Textual's ``DeliveryControls`` row; `QueueDeliveryControls` owns its text."""

    def __init__(self, composer: PromptComposer) -> None:
        super().__init__(composer)
        self.setWindowFlags(Qt.WindowType.Widget)
        row = hbox(self, margins=(UiGap.frame, UiGap.tight, UiGap.frame, UiGap.tight), spacing=UiGap.loose)
        row.addWidget(QLabel(self.notice, self), 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(QtSendNow(composer, self.send_now_label), 1)
        self.reveal: RowRest = ROW_REST
        self.hide()


class QtQueueInspection(PresentedWindow, QueueInspectionOwner, metaclass=PyQtWidgetMeta):
    """Textual's ``QueueInspection`` as a dialog; `QueueInspectionOwner` owns the reading,
    the actions and how they settle."""

    def __init__(self, submissions: ConversationSubmissions, renderer: QtLineRenderer,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.heading)
        self.inspect_submissions(submissions)
        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)
        heading = QLabel(self.heading, self)
        heading.setStyleSheet("font-weight: bold;")
        layout.addWidget(heading)
        # A bus-only submissions owner has no queue evidence: there is no queue to detail.
        scroll = QtScrolledPage(self)
        scroll.column.setSpacing(UiGap.tight)
        details = QLabel(renderer.html((self.details_block(),)) if self.evidence is not None else "", scroll)
        details.setWordWrap(True)
        details.setTextFormat(Qt.TextFormat.RichText)
        scroll.column.addWidget(details)
        scroll.column.addStretch(1)
        layout.addWidget(scroll, 1)
        note = wrapped_label(self.unavailable_note, self)
        renderer.bind_role_color(note, MutedRole)
        note.setVisible(bool(self.unavailable_note))
        layout.addWidget(note)
        self.error = wrapped_label("", self)
        renderer.bind_role_color(self.error, FailureRole)
        self.error.hide()
        layout.addWidget(self.error)
        buttons = QDialogButtonBox(self)
        self.send_now_button = buttons.addButton("Send now", QDialogButtonBox.ButtonRole.ApplyRole)
        self.clear_button = buttons.addButton("Clear queued inputs", QDialogButtonBox.ButtonRole.DestructiveRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Close).clicked.connect(self.accept)
        self.enable_actions()
        self.send_now_button.clicked.connect(partial(self.run_action, self.send_now))
        self.clear_button.clicked.connect(partial(self.run_action, self.clear_queue))
        layout.addWidget(buttons)

    def enable_actions(self, enabled: bool = True) -> None:
        available = enabled and self.actions_available
        self.send_now_button.setEnabled(available)
        self.clear_button.setEnabled(available)

    def run_action(self, action) -> None:
        self.enable_actions(False)
        asyncio.ensure_future(action())

    def show_queue_error(self, text: str) -> None:
        self.error.setText(text)
        self.error.show()
        self.enable_actions()

    def close_inspection(self) -> None:
        self.accept()
