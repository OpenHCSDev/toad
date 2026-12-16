"""Inline Qt panel for pasting a bus-connection profile JSON.

Why inline (QFrame as a child of QtToadApp), not a QDialog: on Qt-for-Android every
QWindow needs its own EGL surface, and allocating one through QRhiBackingStore::flush
races the compositor's deadlock protector (SIGABRT, Pixel 8a tombstone). A frame child
of the main window shares the parent's backing store so the paste surface can open
without the surface-allocation hazard, matching the solution already applied to
`QtMenu` and the removed `QMessageBox` sites in `src/toad/qt/android.py`.
"""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QPlainTextEdit,
    QWidget,
)

from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap
from toad.qt.tap_flash import QtPushButton
from toad.qt.qt_types import hbox, vbox, wrapped_label


class QtProfilePastePanel(QFrame):
    """A labelled multi-line text input with submit and cancel buttons. `open_for(submit)`
    binds the submit callback and reveals the panel; `hide()` is inherited. The panel
    clears its text on each open so a prior paste is not accidentally reused."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        renderer: QtLineRenderer | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self._submit: Callable[[str], object] | None = None
        if renderer is not None:
            renderer.bind_inline_dock(self, "toad-profile-paste")
        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)
        self._prompt = wrapped_label(
            "Paste the profile JSON the bus owner handed over "
            "(agent-comms-connector grant-ui output)",
            self,
        )
        layout.addWidget(self._prompt)
        self._editor = QPlainTextEdit(self)
        self._editor.setPlaceholderText("{...profile JSON...}")
        self._editor.setMinimumHeight(140)
        layout.addWidget(self._editor, 1)
        buttons = hbox(spacing=UiGap.frame)
        cancel = QtPushButton("Cancel", self)
        cancel.clicked.connect(self._cancel)
        buttons.addWidget(cancel)
        buttons.addStretch(1)
        submit = QtPushButton("Hold profile", self)
        submit.setDefault(True)
        submit.clicked.connect(self._fire)
        buttons.addWidget(submit)
        layout.addLayout(buttons)
        self.hide()

    def open_for(self, submit: Callable[[str], object]) -> None:
        """Reveal the panel and bind the callback a submit will invoke with the pasted
        text. A previous session's text is cleared so the panel always opens empty."""
        self._submit = submit
        self._editor.clear()
        self.show()
        self._editor.setFocus()

    def _cancel(self) -> None:
        self._submit = None
        self.hide()

    def _fire(self) -> None:
        submit, self._submit = self._submit, None
        self.hide()
        if submit is not None:
            submit(self._editor.toPlainText())
