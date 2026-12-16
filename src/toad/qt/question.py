"""The Qt question widget: a conversation's inline consent prompt.

A conversation asks a question through `Conversation.ask(options, title, callback)`; on the
Textual side the sibling `Question` widget in `toad/widgets/question.py` renders the title
and option rows, and the user's pick fires the `Answer` back. The Qt backend hands the same
Ask to this widget, mounted as the conversation view's bottom-dock over the composer.

`QuestionContext` is the toolkit-neutral owner (plain mixin in `toad/question_actions.py`);
`QuestionAction` and its `SelectKindAction` family declare the keys and `apply()` bodies both
backends share. Qt iterates the family through `ActionKeys.bind_family(SelectKindAction)` —
every `AllowOnceAction` / `AllowAlwaysAction` / `RejectOnceAction` / `RejectAlwaysAction`
member fires on its own declared key, same as Textual, with no hand-rolled roster here.
"""

from __future__ import annotations

from functools import partial

from PySide6.QtCore import Qt
from PySide6.QtGui import QResizeEvent, QShortcut
from PySide6.QtWidgets import QBoxLayout, QFrame, QPushButton, QSizePolicy, QWidget

from toad.answer import Answer, Ask
from toad.client.input_attention import InputAttention
from toad.question_actions import ChoiceQuestion, SelectKindAction
from toad.widget_contracts import DismissibleContract
from toad.qt.metrics import UiGap, delete_layout_widgets
from toad.qt.tap_flash import QtPushButton
from toad.qt.qt_types import vbox, wrapped_label

class QtQuestion(ChoiceQuestion, QFrame, DismissibleContract):
    """Qt's inline question. A hidden panel at the bottom of the conversation view that fills
    with the title and option buttons when the conversation asks, and tucks itself away once
    the user picks or the question is retracted.
    """

    def __init__(self, app, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ask: Ask | None = None
        # An open question requires input: the window title blinks while one waits, as
        # Textual's prompt question blinks the terminal title (`InputAttention`).
        self.app = app
        self.attention: InputAttention = app.input_attention
        self.destroyed.connect(partial(self.attention.release, self))
        # Parent self — a parentless QLabel on Qt-for-Android becomes a top-level window
        # with its own EGL surface and can recurse into the deadlock protector during
        # the first-paint flush of the conversation view (same shape as PR #1885).
        self._title = wrapped_label(parent=self)
        self._title.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._options_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._options_row.setContentsMargins(0, UiGap.tight, 0, 0)
        self._options_row.setSpacing(UiGap.normal)
        column = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.tight)
        column.addWidget(self._title)
        column.addLayout(self._options_row)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        app.renderer.bind_inline_dock(self, "toad-inline-question")
        self._buttons: list[QPushButton] = []
        self._shortcuts: list[QShortcut] = []

    @property
    def options(self) -> tuple[Answer, ...]:
        """`QuestionContext` contract — the Ask's options or an empty tuple when retracted.
        `SelectKindAction.available` reads this through `context.question.options`."""
        return tuple(self._ask.options) if self._ask is not None else ()

    @property
    def accepts_selection(self) -> bool:
        """`QuestionContext` contract — true while an Ask is unresolved."""
        return self._ask is not None

    @property
    def selection(self) -> int:
        """The currently-focused option's index. `SelectAction` (Enter) commits this one."""
        for index, button in enumerate(self._buttons):
            if button.hasFocus():
                return index
        return 0

    def select_answer(self, index: int) -> None:
        """`QuestionContext` contract — commit the option at `index`. Qt's commit path is
        just `_pick`: fire the Ask's callback and retract. `SelectKindAction.apply` reaches
        here through the declared-key family, same as Textual's post_message path."""
        self._pick(index)

    def update(self, ask: Ask) -> None:
        """Fill in a new question. Called by ConversationView.ask when the conversation asks."""
        self._clear_options()
        self._ask = ask
        self._title.setText(ask.question)
        self._title.setVisible(bool(ask.question))
        for index, answer in enumerate(ask.options):
            button = QtPushButton(answer.text)
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            button.clicked.connect(lambda _checked=False, idx=index: self._pick(idx))
            self._buttons.append(button)
            self._options_row.addWidget(button)
        self._options_row.addStretch(1)
        self._relayout_options()
        # Declared-key family: every SelectKindAction member (AllowOnceAction / AllowAlwaysAction
        # / RejectOnceAction / RejectAlwaysAction) binds its own TextEntryMode keys; `available`
        # silently skips the kinds this Ask doesn't offer. Same source of truth as Textual.
        self._shortcuts = self.app.action_keys.bind_family(
            self, SelectKindAction, self,
            scope=Qt.ShortcutContext.WindowShortcut,
        )
        self.show()
        self.attention.require(self)
        if self._buttons:
            self._buttons[0].setFocus()

    def retract(self) -> None:
        self._clear_options()
        self._ask = None
        self.hide()
        self.attention.release(self)

    def withdraw(self, ask: Ask) -> None:
        """Its asker withdrew `ask`: tuck away only if it is still the one shown."""
        if self._ask is ask:
            self.retract()

    def dismiss_control(self) -> None:
        """A cross-toolkit consumer can dismiss the question panel the same way as any other
        DismissibleContract — retracting the Ask and tucking the panel away."""
        self.retract()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._relayout_options()

    def _relayout_options(self) -> None:
        if not self._buttons:
            return
        avail = max(0, self.width() - 2 * UiGap.frame)
        needed = sum(button.sizeHint().width() for button in self._buttons) + UiGap.normal * max(
            0, len(self._buttons) - 1
        )
        stacked = avail > 0 and needed > avail
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        if self._options_row.direction() != direction:
            self._options_row.setDirection(direction)
            self._options_row.setStretch(len(self._buttons), 0 if stacked else 1)

    def _clear_options(self) -> None:
        delete_layout_widgets(self._options_row)
        self._buttons.clear()
        for shortcut in self._shortcuts:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._shortcuts.clear()

    def _pick(self, index: int) -> None:
        if self._ask is None or index < 0 or index >= len(self._ask.options):
            return
        chosen: Answer = self._ask.options[index]
        callback = self._ask.callback
        self.retract()
        if callback is not None:
            callback(chosen)
