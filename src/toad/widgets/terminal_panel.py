"""Textual embedded PTY terminal sidebar panel over the shared ``TerminalPanelView`` owner."""

from __future__ import annotations

from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.events import Show, Unmount
from textual.widgets import Button, Input, Static

from toad.client.terminal_panel import TerminalPanelView
from toad.widgets.side_bar import SidebarPanelWidget


class TerminalPanel(TerminalPanelView, SidebarPanelWidget, Vertical):
    """Textual right-sidebar interactive PTY shell inheriting shared ``TerminalPanelView``."""

    def __init__(self, checkout: Path) -> None:
        super().__init__()
        self.init_terminal_view(checkout)

    def compose(self) -> ComposeResult:
        with Horizontal(id="terminal-header-bar"):
            yield Static(f"{self.checkout_path.name} · shell", id="terminal-header")
            yield Button("Ctrl+C", id="terminal-interrupt")
            yield Button("Restart", id="terminal-restart")
        with VerticalScroll(id="terminal-scroll"):
            yield Static("", id="terminal-screen", markup=False)
        yield Input(placeholder="Run command in shell…", id="terminal-input")

    @on(Show)
    def _on_show(self) -> None:
        if self.execution is None:
            self.run_worker(self.start_shell(), group="terminal-shell")

    @on(Unmount)
    def _on_unmount(self) -> None:
        if self.execution is not None:
            self.run_worker(self.close_shell(), group="terminal-shell")

    @on(Button.Pressed, "#terminal-interrupt")
    def _on_interrupt(self) -> None:
        self.run_worker(self.send_interrupt(), group="terminal-io")

    @on(Button.Pressed, "#terminal-restart")
    def _on_restart(self) -> None:
        self.run_worker(self.restart_shell(), group="terminal-shell")

    @on(Input.Submitted, "#terminal-input")
    def _on_submit(self, event: Input.Submitted) -> None:
        value = event.value
        event.input.value = ""
        self.run_worker(self.send_input(value + "\r"), group="terminal-io")

    def present_terminal_header(self, text: str) -> None:
        if self.is_mounted:
            self.query_one("#terminal-header", Static).update(text)

    def present_terminal_text(self, text: str) -> None:
        if self.is_mounted:
            self.query_one("#terminal-screen", Static).update(text)
