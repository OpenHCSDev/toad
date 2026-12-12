"""Textual embedded PTY terminal sidebar panel over the shared ``TerminalPanelView`` owner."""

from __future__ import annotations

from pathlib import Path

from textual import on
from textual.app import ComposeResult
from textual.containers import Grid, Vertical
from textual.events import Mount, Resize, Show, Unmount
from textual.widgets import Button, Input, Static

from live_surfaces.terminal.ansi import TerminalDamage
from toad.client.terminal_panel import TerminalPanelView
from toad.widgets.sidebar_panel import SidebarPanelWidget
from toad.widgets.terminal import Terminal


class SidebarTerminal(Terminal):
    """The existing styled terminal renderer, sized by its sidebar's execution owner."""

    def __init__(self, owner: TerminalPanelView) -> None:
        super().__init__()
        self.owner = owner
        self.id = "terminal-screen"

    def resize_process(self, width: int, height: int) -> None:
        self.owner.resize_terminal(width, height)


class TerminalPanel(TerminalPanelView, SidebarPanelWidget, Vertical):
    """Textual right-sidebar interactive PTY shell inheriting shared ``TerminalPanelView``."""

    DEFAULT_CSS = """
    TerminalPanel {
        height: 1fr;
        #terminal-header-bar {
            height: auto;
            grid-size: 2;
            grid-columns: 1fr 1fr;
            grid-rows: 1;
        }
        #terminal-header { width: 1fr; height: 1; }
        #terminal-header-bar Button {
            width: auto;
            min-width: 0;
            height: 1;
            border: none;
            padding: 0 1;
        }
        SidebarTerminal { width: 1fr; height: 1fr; }
        #terminal-input { height: 3; }
    }
    """

    def __init__(self, checkout: Path) -> None:
        super().__init__()
        self.init_terminal_view(checkout)
        self.screen_view = SidebarTerminal(self)

    def compose(self) -> ComposeResult:
        yield Static(f"{self.checkout_path.name} · shell", id="terminal-header")
        with Grid(id="terminal-header-bar"):
            yield Button("Ctrl+C", id="terminal-interrupt")
            yield Button("Restart", id="terminal-restart")
        yield self.screen_view
        yield Input(placeholder="Run command in shell…", id="terminal-input")

    @on(Mount)
    @on(Resize)
    def _arrange_terminal_controls(self) -> None:
        bar = self.query_one("#terminal-header-bar", Grid)
        widths = tuple(
            button.get_content_width(self.size, self.screen.size) + button.styles.gutter.width
            for button in bar.query(Button)
        )
        bar.styles.grid_size_columns = self.header_columns(bar.size.width, widths, 0)

    @on(Show)
    def _on_show(self) -> None:
        if self.execution is None:
            self.run_worker(self.start_shell(), group="terminal-shell")

    @on(Unmount)
    async def _on_unmount(self) -> None:
        await self.close_shell()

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

    def present_execution(self, damage: TerminalDamage) -> None:
        self.screen_view.set_state(self._state)
        self.screen_view.set_write_to_stdin(self.send_input)
        if self.is_mounted:
            self.screen_view.project_state(damage)
