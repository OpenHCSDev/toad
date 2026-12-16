"""Provider sign-in in the same native terminal surface as the Qt sidebar."""
from __future__ import annotations

from abc import abstractmethod
from functools import partial
from typing import Any

from agent_comms.execution.provider_account import DEFAULT_PROVIDER_ACCOUNT, ProviderAccount
from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import QPushButton
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from live_surfaces.terminal import ansi
from toad.client.provider_login import (
    NativeProviderLoginCommand,
    ProviderLoginModal,
    ProviderLoginPresentation,
    ProviderLoginTerminalView,
)
from toad.terminal_execution import TerminalExecution, TerminalOutput
from toad.qt.metrics import UiGap
from toad.qt.presented_window import PresentedWindow
from toad.qt.qt_types import vbox
from toad.qt.terminal_surface import QtTerminalPanel


class QtProviderLoginTerminal(ProviderLoginTerminalView, QtTerminalPanel):
    """The existing Qt terminal displays the connection's original login operation."""

    def __init__(self, app, execution: TerminalOutput, parent=None) -> None:
        super().__init__(app, parent)
        self.init_provider_login(execution)
        self._detected_url: str | None = None
        self.restart_button.hide()
        self.command_input.setPlaceholderText("Paste code or URL…")
        self.command_input.setClearButtonEnabled(True)
        self.send_button.setText("Send")
        self.open_link_button = QPushButton("Open link", self._header_bar)
        self.open_link_button.clicked.connect(self._open_detected_url)
        self.open_link_button.setEnabled(False)
        self.paste_button = QPushButton("Paste", self._header_bar)
        self.paste_button.clicked.connect(self._paste_clipboard)
        self._arrange_terminal_controls()
        self.header_label.setText(self.title)

    def _open_detected_url(self) -> None:
        if self._detected_url:
            QDesktopServices.openUrl(QUrl(self._detected_url))

    def _paste_clipboard(self) -> None:
        clipboard = QGuiApplication.clipboard()
        text = clipboard.text().strip() if clipboard is not None else ""
        if text:
            self.command_input.setText(text)
        self.command_input.setFocus()

    def present_execution(self, damage: ansi.TerminalDamage) -> None:
        super().present_execution(damage)
        url = self.latest_url()
        if url != self._detected_url:
            self._detected_url = url
            self.open_link_button.setEnabled(url is not None)

    def present_terminal_header(self, text: str) -> None:
        self.header_label.setText(self.title)

    def focus_terminal_surface(self) -> None:
        self.command_input.setFocus()


class QtProviderLoginDialog(ProviderLoginModal, PresentedWindow, metaclass=PyQtWidgetMeta):
    """Retain the login PTY until its original outcome, or close it when dismissed."""

    def __init__(self, app, execution: TerminalOutput) -> None:
        super().__init__(app)
        self.init_login_modal()
        self.setWindowTitle(ProviderLoginTerminalView.title)
        self.terminal = QtProviderLoginTerminal(app, execution, self)
        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)
        layout.addWidget(self.terminal)
        self.resize(760, 520)
        self.rejected.connect(self._dismissed)

    async def open_login_modal(self) -> None:
        self.open()

    def close_login_modal(self) -> None:
        self.close()
        self.deleteLater()

    async def run(self) -> int:
        return await self.run_login_modal()


class QtProviderLoginPresentation(ProviderLoginPresentation):
    """Shared Qt presentation of local and Core-hosted provider login."""

    @property
    @abstractmethod
    def login_host(self) -> Any: ...

    async def run_provider_login(
        self,
        *,
        provider: str = "",
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> int:
        host = self.login_host
        command = await host.preparation.run_thread(
            partial(
                NativeProviderLoginCommand.prepare,
                str(host.project_dir.path),
                provider=provider,
                account=account,
                action=action,
            ),
        )
        return await self.present_provider_login(TerminalExecution(command))

    async def present_provider_login(self, execution: TerminalOutput) -> int:
        return await QtProviderLoginDialog(self.login_host, execution).run()
