from __future__ import annotations

import asyncio
from dataclasses import dataclass
from math import ceil

from agent_comms.transport.terminal_wire import TerminalGeometry
from PySide6.QtCore import QEvent, QObject, QPointF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QTextLayout
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QGridLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QWidget,
)
from live_surfaces.terminal.ansi import TerminalDamage, TerminalState, WholeTerminal
from toad.client.connection import CoreConnection
from toad.client.terminal_panel import ClippedViewportRepaint, TerminalPanelView
from pyqt_reactive.widgets.layout_metrics import UiGap
from toad.qt.tap_flash import QtPushButton
from toad.qt.surface_rows import QtSurfaceRows
from toad.terminal_execution import TerminalScreen
from toad.thread_sidebar_declarations import TerminalSidebarPanel
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from toad.qt.qt_types import DeferredSidebarPanel, QtThreadSidebarPanelBody, hbox, vbox
from ui_theme.scheme import BackgroundColour

@dataclass(frozen=True)
class QtViewportRepaint(ClippedViewportRepaint):
    view: QtTerminalView

    @property
    def first_row(self) -> int:
        return self.view.verticalScrollBar().value()

    @property
    def visible_row_count(self) -> int:
        return self.view.visible_rows

    def repaint_all(self) -> None:
        self.view.viewport().update()

    def repaint_visible(self, offset: int, count: int) -> None:
        view = self.view
        view.viewport().update(QRect(
            0, offset * view.row_height,
            view.viewport().width(), count * view.row_height,
        ))


class QtTerminalView(TerminalScreen, QtSurfaceRows, QAbstractScrollArea):
    """History size changes scrollbar geometry, never the number of rows painted."""

    resized = Signal(int, int)

    def __init__(self, renderer, parent=None) -> None:
        super().__init__(parent)
        self.renderer = renderer
        self.state: TerminalState | None = None
        self._layouts: dict[int, tuple[tuple, QTextLayout]] = {}
        font = QFont("monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.setFont(font)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        renderer.themed(self, self._theme_changed)

    @property
    def row_height(self) -> int:
        return max(1, self.fontMetrics().height())

    @property
    def cell_width(self) -> int:
        return max(1, self.fontMetrics().horizontalAdvance("M"))

    @property
    def terminal_geometry(self) -> TerminalGeometry:
        return TerminalGeometry(
            max(1, self.viewport().width() // self.cell_width),
            max(1, self.viewport().height() // self.row_height),
        )

    @property
    def visible_rows(self) -> int:
        return ceil(self.viewport().height() / self.row_height)

    def set_state(self, state: TerminalState) -> None:
        if state is not self.state:
            self.state = state
            self._layouts.clear()

    def _theme_changed(self) -> None:
        self._layouts.clear()
        self.viewport().update()

    def project_state(self, damage: TerminalDamage) -> None:
        state = self.state
        if state is None:
            return
        bar = self.verticalScrollBar()
        at_bottom = bar.value() == bar.maximum()
        bar.setPageStep(max(1, self.viewport().height() // self.row_height))
        bar.setRange(0, max(0, state.row_count - bar.pageStep()))
        horizontal = self.horizontalScrollBar()
        horizontal.setPageStep(max(1, self.viewport().width() // self.cell_width))
        horizontal.setRange(0, max(0, state.width - horizontal.pageStep()))
        if at_bottom:
            bar.setValue(bar.maximum())
        state.repaint(damage, QtViewportRepaint(self))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        super().resizeEvent(event)
        geometry = self.terminal_geometry
        self.resized.emit(geometry.width, geometry.height)
        if self.state is not None:
            self.project_state(WholeTerminal())

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802 - Qt virtual
        self.viewport().update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        painter = QPainter(self.viewport())
        painter.setClipRegion(event.region())
        painter.fillRect(event.rect(), QColor(self.renderer.theme(BackgroundColour)))
        state = self.state
        if state is None:
            return
        first = self.verticalScrollBar().value()
        left = -self.horizontalScrollBar().value() * self.cell_width
        self._layouts = self.paint_surface(
            painter, state, self.font(), QPointF(left, -first * self.row_height),
            self.viewport().rect(), self._layouts,
        )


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


class QtTerminalWidget(TerminalPanelView, QtThreadSidebarPanelBody, metaclass=PyQtWidgetMeta):

    """Qt right-sidebar interactive PTY shell inheriting shared ``TerminalPanelView``."""

    screen_view: QtTerminalView
    panel_type = TerminalSidebarPanel

    @property
    def terminal_connection(self) -> CoreConnection:
        return self._app.coordination_access.connection

    def __init__(self, app, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self._app = app
        self._tasks: set[asyncio.Task] = set()
        self.init_terminal_view(app.project_dir.path)

        outer = vbox(self, spacing=UiGap.tight)

        top = vbox(spacing=UiGap.tight)
        self.header_label = QLabel(f"{self.checkout_path.name} · shell", self)
        self.header_label.setObjectName("toad-terminal-header")
        self.header_label.setMinimumWidth(0)
        self.header_label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.interrupt_button = QtPushButton("Ctrl+C", self)
        self.interrupt_button.clicked.connect(lambda: self._spawn(self.send_interrupt()))
        self.restart_button = QtPushButton("Restart", self)
        self.restart_button.clicked.connect(lambda: self._spawn(self.restart_shell()))
        self.keys_button = QtPushButton(self.keys_label, self)
        self.keys_button.setToolTip(self.keys_help)
        self.keys_button.clicked.connect(
            lambda: self._spawn(self.send_keys(self._take_input()))
        )
        top.addWidget(self.header_label)
        self._header_bar = QWidget(self)
        self._header_bar.setMinimumWidth(0)
        self._header_actions = QGridLayout(self._header_bar)
        self._header_actions.setContentsMargins(0, 0, 0, 0)
        self._header_actions.setSpacing(UiGap.tight)
        self._header_actions.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self._header_actions.addWidget(self.interrupt_button, 0, 0)
        self._header_actions.addWidget(self.restart_button, 0, 1)
        self._header_actions.addWidget(self.keys_button, 0, 2)
        top.addWidget(self._header_bar)
        outer.addLayout(top)

        self.screen_view = QtTerminalView(app.renderer, self)
        self.screen_view.setObjectName("toad-terminal-screen")
        self.screen_view.resized.connect(self.resize_terminal)
        self.screen_view.installEventFilter(self)
        outer.addWidget(self.screen_view, 1)

        bottom = hbox(spacing=UiGap.tight)
        self.command_input = QLineEdit(self)
        self.command_input.setObjectName("toad-terminal-input")
        self.command_input.setPlaceholderText("Run command in shell…")
        self.command_input.returnPressed.connect(self._send_line)
        self.send_button = QtPushButton("Run", self)
        self.send_button.clicked.connect(self._send_line)
        bottom.addWidget(self.command_input, 1)
        bottom.addWidget(self.send_button)
        outer.addLayout(bottom)

        app.renderer.themed(self, self._paint_theme)
        self._header_bar.installEventFilter(self)

    def _paint_theme(self) -> None:
        self.setStyleSheet(
            self._app.renderer.sidebar_panel_sheet(
                header_selector="#toad-terminal-header",
                text_selector="#toad-terminal-screen",
                focus_border_selector="#toad-terminal-screen",
                input_selector="#toad-terminal-input",
            )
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

    def _take_input(self) -> str:
        text = self.command_input.text()
        self.command_input.clear()
        return text

    def _send_line(self) -> None:
        self._spawn(self.send_line(self._take_input()))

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
        if watched is self.screen_view and event.type() == QEvent.Type.ShortcutOverride:
            event.accept()
            return True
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


class QtTerminalPanel(
    QtTerminalWidget,
    DeferredSidebarPanel,
    declared_name="terminal_surface",
):
    """Sidebar terminal panel registered for deferred Qt loading."""
