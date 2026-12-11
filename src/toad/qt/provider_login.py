"""Provider sign-in in the same native terminal surface as the Qt sidebar."""
from __future__ import annotations

import asyncio

from PySide6.QtWidgets import QDialog, QVBoxLayout
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.client.provider_login import ProviderLoginTerminalView
from toad.terminal_execution import TerminalOutput
from toad.qt.presented_window import PresentedWindow
from toad.qt.terminal_surface import QtTerminalPanel


class QtProviderLoginTerminal(ProviderLoginTerminalView, QtTerminalPanel):
    """The existing Qt terminal displays the connection's original login operation."""

    def __init__(self, app, execution: TerminalOutput, parent=None) -> None:
        super().__init__(app, parent)
        self.init_provider_login(execution)
        self.command_input.hide()
        self.send_button.hide()
        self.restart_button.hide()
        self.header_label.setText(self.title)

    def present_terminal_header(self, text: str) -> None:
        self.header_label.setText(self.title)


class QtProviderLoginDialog(PresentedWindow, QDialog, metaclass=PyQtWidgetMeta):
    """Retain the login PTY until its original outcome, or close it when dismissed."""

    def __init__(self, app, execution: TerminalOutput) -> None:
        super().__init__(app)
        self.setWindowTitle(ProviderLoginTerminalView.title)
        self.terminal = QtProviderLoginTerminal(app, execution, self)
        layout = QVBoxLayout(self)
        layout.addWidget(self.terminal)
        self.resize(760, 520)
        self._running: asyncio.Task | None = None
        self.rejected.connect(self._dismissed)

    def _dismissed(self) -> None:
        if self._running is not None:
            self._running.cancel()

    async def run(self) -> int:
        self._running = asyncio.current_task()
        self.open()
        try:
            await self.terminal.start_shell()
            self.terminal.screen_view.setFocus()
            outcome = await self.terminal.execution.wait()
            return outcome.return_code
        finally:
            self._running = None
            await self.terminal.close_shell()
            self.close()
            self.deleteLater()
