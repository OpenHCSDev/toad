"""Qt embedded PTY terminal sidebar panel over the shared ``TerminalPanelView`` owner."""

from __future__ import annotations

import asyncio
from PySide6.QtCore import QEvent, QObject, Qt
from live_surfaces.terminal.ansi import TerminalDamage, WholeTerminal
from PySide6.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    FloatToneColour,
    ForegroundColour,
    RuleColour,
)

from toad.client.terminal_panel import TerminalPanelView
from toad.qt.metrics import UiGap
from toad.qt.terminal_view import QtTerminalView
from toad.qt.placement import DeferredSidebarPanel
from toad.thread_sidebar_declarations import TerminalSidebarPanel, ThreadSidebarPanelBody

_SPECIAL_KEYS: dict[Qt.Key, str] = {
    Qt.Key.Key_Return: "\r",
    Qt.Key.Key_Enter: "\r",
    Qt.Key.Key_Backspace: "\x7f",
    Qt.Key.Key_Tab: "\t",
    Qt.Key.Key_Escape: "\x1b",
    Qt.Key.Key_Up: "\x1b[A",
    Qt.Key.Key_Down: "\x1b[B",
    Qt.Key.Key_Right: "\x1b[C",
    Qt.Key.Key_Left: "\x1b[D",
}


class QtTerminalPanel(ThreadSidebarPanelBody, TerminalPanelView, QWidget):
    """Qt right-sidebar interactive PTY shell inheriting shared ``TerminalPanelView``."""

    panel_type = TerminalSidebarPanel

    def __init__(self, app, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self._app = app
        self._tasks: set[asyncio.Task] = set()
        self.init_terminal_view(app.project_dir.path)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(UiGap.tight)

        top = QVBoxLayout()
        top.setContentsMargins(0, 0, 0, 0)
        top.setSpacing(UiGap.tight)
        self.header_label = QLabel(f"{self.checkout_path.name} · shell", self)
        self.header_label.setObjectName("toad-terminal-header")
        self.header_label.setMinimumWidth(0)
        self.header_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.interrupt_button = QPushButton("Ctrl+C", self)
        self.interrupt_button.clicked.connect(lambda: self._spawn(self.send_interrupt()))
        self.restart_button = QPushButton("Restart", self)
        self.restart_button.clicked.connect(lambda: self._spawn(self.restart_shell()))
        top.addWidget(self.header_label)
        self._header_bar = QWidget(self)
        self._header_bar.setMinimumWidth(0)
        self._header_actions = QGridLayout(self._header_bar)
        self._header_actions.setContentsMargins(0, 0, 0, 0)
        self._header_actions.setSpacing(UiGap.tight)
        self._header_actions.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._header_actions.addWidget(self.interrupt_button, 0, 0)
        self._header_actions.addWidget(self.restart_button, 0, 1)
        top.addWidget(self._header_bar)
        outer.addLayout(top)

        self.screen_view = QtTerminalView(app.renderer, self)
        self.screen_view.setObjectName("toad-terminal-screen")
        self.screen_view.resized.connect(self.resize_terminal)
        self.screen_view.installEventFilter(self)
        outer.addWidget(self.screen_view, 1)

        bottom = QHBoxLayout()
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(UiGap.tight)
        self.command_input = QLineEdit(self)
        self.command_input.setPlaceholderText("Run command in shell…")
        self.command_input.returnPressed.connect(self._send_line)
        self.send_button = QPushButton("Run", self)
        self.send_button.clicked.connect(self._send_line)
        bottom.addWidget(self.command_input, 1)
        bottom.addWidget(self.send_button)
        outer.addLayout(bottom)

        app.renderer.themed(self, self._paint_theme)
        self._header_bar.installEventFilter(self)

    def _paint_theme(self) -> None:
        r = self._app.renderer
        fg = r.theme(ForegroundColour)
        bg = r.theme(BackgroundColour)
        surface = r.theme(FloatToneColour)
        rule = r.theme(RuleColour)
        accent = r.theme(AccentColour)
        self.setStyleSheet(
            f"#toad-terminal-header {{ color: {fg}; font-weight: bold; }}"
            f"#toad-terminal-screen {{ background: {bg}; color: {fg};"
            f" border: 1px solid {rule}; border-radius: 4px; }}"
            f"#toad-terminal-screen:focus {{ border-color: {accent}; }}"
            f"QPushButton {{ background: {surface}; color: {fg}; border: 1px solid {rule};"
            f" border-radius: 4px; padding: 3px 8px; }}"
        )

    def _spawn(self, coro) -> None:
        task = asyncio.ensure_future(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def bind(self, view) -> None:
        checkout = (view.view_project() or self._app.project_dir).path
        if self.set_checkout(checkout):
            self.header_label.setText(f"{checkout.name} · shell")
            if self.execution is not None:
                self._spawn(self.restart_shell())

    @property
    def is_attached(self) -> bool:
        return self.isVisible()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt virtual method name
        super().showEvent(event)
        if self.execution is None:
            self._spawn(self.start_shell())
        else:
            self.present_execution(WholeTerminal())

    def _send_line(self) -> None:
        text = self.command_input.text()
        self.command_input.clear()
        self._spawn(self.send_input(text + "\r"))

    def _arrange_terminal_controls(self) -> None:
        buttons = self._header_bar.findChildren(
            QPushButton, options=Qt.FindChildOption.FindDirectChildrenOnly
        )
        columns = self.header_columns(
            self._header_bar.width(),
            tuple(button.minimumSizeHint().width() for button in buttons),
            self._header_actions.horizontalSpacing(),
        )
        for index, button in enumerate(buttons):
            self._header_actions.addWidget(button, index // columns, index % columns)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt virtual
        if watched is self._header_bar and event.type() == QEvent.Type.Resize:
            self._arrange_terminal_controls()
        if watched is self.screen_view and event.type() == QEvent.Type.KeyPress:
            key = event.key()  # type: ignore[attr-defined]
            mods = event.modifiers()  # type: ignore[attr-defined]
            if mods & Qt.KeyboardModifier.ControlModifier and Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
                ctrl_char = chr(int(key) - int(Qt.Key.Key_A) + 1)
                self._spawn(self.send_input(ctrl_char))
                return True
            if mapped := _SPECIAL_KEYS.get(key):
                self._spawn(self.send_input(mapped))
                return True
            text = event.text()  # type: ignore[attr-defined]
            if text:
                self._spawn(self.send_input(text))
                return True
        return super().eventFilter(watched, event)

    def present_terminal_header(self, text: str) -> None:
        self.header_label.setText(text)

    def present_execution(self, damage: TerminalDamage) -> None:
        self.screen_view.set_state(self._state)
        self.screen_view.project_state(damage)


class TerminalPanelDeferredSidebarPanel(DeferredSidebarPanel):
    @classmethod
    def build(cls, pane) -> QtTerminalPanel:
        panel = QtTerminalPanel(pane.app, pane)
        panel.setVisible(False)
        panel.bind(pane._view)
        return panel
