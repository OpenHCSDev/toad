"""Provider sign-in in the same native terminal surface as the Qt sidebar."""
from __future__ import annotations

from PySide6.QtWidgets import QDialog, QVBoxLayout
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.client.provider_login import ProviderLoginModal, ProviderLoginTerminalView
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


class QtProviderLoginDialog(ProviderLoginModal, PresentedWindow, QDialog, metaclass=PyQtWidgetMeta):
    """Retain the login PTY until its original outcome, or close it when dismissed."""

    def __init__(self, app, execution: TerminalOutput) -> None:
        super().__init__(app)
        self.init_login_modal()
        self.setWindowTitle(ProviderLoginTerminalView.title)
        self.terminal = QtProviderLoginTerminal(app, execution, self)
        layout = QVBoxLayout(self)
        layout.addWidget(self.terminal)
        self.resize(760, 520)
        self.rejected.connect(self._dismissed)

    async def open_login_modal(self) -> None:
        self.open()

    def focus_login_terminal(self) -> None:
        self.terminal.screen_view.setFocus()

    def close_login_modal(self) -> None:
        self.close()
        self.deleteLater()

    async def run(self) -> int:
        return await self.run_login_modal()
