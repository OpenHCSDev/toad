"""Provider sign-in in the same native terminal surface as the Qt sidebar."""
from __future__ import annotations

import asyncio

from PySide6.QtWidgets import QDialog, QVBoxLayout
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.client.provider_login import NativeProviderLoginCommand
from toad.qt.presented_window import PresentedWindow
from toad.qt.terminal_surface import QtTerminalPanel


class QtProviderLoginTerminal(QtTerminalPanel):
    """Only the command differs from the existing interactive terminal panel."""

    def __init__(self, app, command: NativeProviderLoginCommand, parent=None) -> None:
        self._login_command = command
        super().__init__(app, parent)
        self.command_input.hide()
        self.send_button.hide()
        self.restart_button.hide()
        self.header_label.setText("Connect a provider")

    def make_shell_command(self) -> NativeProviderLoginCommand:
        return self._login_command

    def present_terminal_header(self, text: str) -> None:
        self.header_label.setText("Connect a provider")


class QtProviderLoginDialog(PresentedWindow, QDialog, metaclass=PyQtWidgetMeta):
    """Retain the login PTY until its original outcome, or close it when dismissed."""

    def __init__(self, app, command: NativeProviderLoginCommand) -> None:
        super().__init__(app)
        self.setWindowTitle("Connect a provider")
        self.terminal = QtProviderLoginTerminal(app, command, self)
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
            outcome = await self.terminal.execution.operation.wait()
            return outcome.return_code
        finally:
            self._running = None
            await self.terminal.close_shell()
            self.close()
            self.deleteLater()
