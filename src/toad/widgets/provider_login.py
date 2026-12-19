"""Core-hosted login in Textual's existing styled terminal surface."""
from __future__ import annotations

from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.events import Unmount
from textual.screen import ModalScreen
from textual.widgets import Button

from toad.client.host import CommsHost
from toad.client.provider_login import ProviderLoginModal, ProviderLoginTerminalView
from toad.client.provider_login_presentation import ProviderLoginPresentation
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

    def focus_terminal_surface(self) -> None:
        self.screen_view.focus()


class ProviderLoginScreen(ProviderLoginModal, ModalScreen[None]):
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
        self.init_login_modal()
        self.terminal = ProviderLoginTerminal(checkout, execution)

    def compose(self) -> ComposeResult:
        with Vertical(id="provider-login-dialog"):
            yield self.terminal
            yield Button("Back", id="provider-login-back")

    @on(Button.Pressed, "#provider-login-back")
    @on(Unmount)
    def _on_login_dismissed(self) -> None:
        self._dismissed()

    async def open_login_modal(self) -> None:
        await self._login_app.push_screen(self)

    def close_login_modal(self) -> None:
        if self.is_mounted:
            self.dismiss()

    async def run(self, app) -> int:
        self._login_app = app
        return await self.run_login_modal()


class TextualProviderLoginPresentation(ProviderLoginPresentation):
    """Textual presents the connection's original local or hosted login operation."""

    app: CommsHost

    @property
    def login_host(self) -> CommsHost:
        return self.app

    async def present_provider_login(self, execution: TerminalOutput) -> int:
        return await ProviderLoginScreen(self.app.project_dir.path, execution).run(self.app)
