"""Core-hosted login in Textual's existing styled terminal surface."""
from __future__ import annotations

import asyncio
from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.events import Unmount
from textual.screen import ModalScreen
from textual.widgets import Button

from toad.client.provider_login import ProviderLoginTerminalView
from toad.terminal_execution import TerminalOutput
from toad.widgets.terminal_panel import TerminalPanel


class ProviderLoginTerminal(ProviderLoginTerminalView, TerminalPanel):
    """Only the original operation differs from the existing terminal panel."""

    DEFAULT_CSS = """
    ProviderLoginTerminal {
        #terminal-header-bar, #terminal-input { display: none; }
    }
    """

    def __init__(self, checkout: Path, execution: TerminalOutput) -> None:
        super().__init__(checkout)
        self.init_provider_login(execution)


class ProviderLoginScreen(ModalScreen[None]):
    """Keep the original hosted session until completion or explicit dismissal."""

    DEFAULT_CSS = """
    ProviderLoginScreen {
        align: center middle;
        #provider-login-dialog {
            width: 90%;
            height: 90%;
            border: round $primary;
            background: $surface;
        }
        #provider-login-back { dock: bottom; }
    }
    """

    def __init__(self, checkout: Path, execution: TerminalOutput) -> None:
        super().__init__()
        self.terminal = ProviderLoginTerminal(checkout, execution)
        self._running: asyncio.Task | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="provider-login-dialog"):
            yield self.terminal
            yield Button("Back", id="provider-login-back")

    @on(Button.Pressed, "#provider-login-back")
    @on(Unmount)
    def _dismissed(self) -> None:
        if self._running is not None:
            self._running.cancel()

    async def run(self, app) -> int:
        self._running = asyncio.current_task()
        try:
            await app.push_screen(self)
            await self.terminal.start_shell()
            self.terminal.screen_view.focus()
            outcome = await self.terminal.execution.wait()
            return outcome.return_code
        finally:
            self._running = None
            await self.terminal.close_shell()
            if self.is_mounted:
                self.dismiss()
