"""The conversation part that owns the shell process and the terminals showing it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from textual import on
from textual.reactive import var
from textual.widget import Widget

from toad.shell import Shell
from toad.shell_slot import NoShell, ShellSlot, ShellSurface
from toad.widgets.history_anchor import HistoryWindow
from toad.widgets.shell_terminal import ShellTerminal


class TerminalShellHost(Widget):
    """Owns one shell process, the terminals that show it, and their counts."""

    _shell_slot: var[ShellSlot] = var(NoShell())

    # Supplied by the concrete conversation further down the MRO.
    working_directory: str
    post: Callable[[ShellTerminal], Awaitable[ShellTerminal]]
    flash_success: Callable[[str], None]
    agent_surface: ShellSurface
    window: HistoryWindow

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._terminal_count = 0
        self._shell_count = 0

    @property
    def shell(self) -> Shell:
        """The live shell, started in the working directory when none is running."""
        self._shell_slot = held = self._shell_slot.running(self._start_shell)
        return held.shell

    def _start_shell(self) -> Shell:
        settings = self.app.settings
        shell = Shell(
            self.working_directory,
            terminal_size=self.get_terminal_dimensions(),
            shell=settings.shell.command,
            start=settings.shell.command_start,
        )
        shell.start(self.agent_surface(shell.events))
        return shell

    async def adopt_shell(self, slot: ShellSlot) -> None:
        """Show a shell this view did not start, such as one kept while detached."""
        self._shell_slot = slot
        await slot.attach(self.agent_surface)

    async def release_shell(self) -> ShellSlot:
        """Hand the shell back to its keeper; this view stops showing it."""
        slot, self._shell_slot = self._shell_slot, NoShell()
        await slot.detach()
        return slot

    async def change_shell_directory(self, path: str) -> None:
        await self._shell_slot.change_directory(path)

    @property
    def shell_directory_pending(self) -> bool:
        return self._shell_slot.directory_pending

    async def post_shell(self, command: str) -> None:
        if command.strip():
            self._shell_count += 1
            width, height = self.get_terminal_dimensions()
            await self.shell.send(command, width, height)

    @on(ShellTerminal.Resized)
    def on_shell_terminal_resized(self, event: ShellTerminal.Resized) -> None:
        self.shell.update_size(event.width, event.height)

    def get_terminal_dimensions(self) -> tuple[int, int]:
        """The (width, height) a new terminal starts at."""
        window = self.window
        width = max(16, window.size.width - 2 - window.styles.scrollbar_size_vertical)
        height = max(8, window.scrollable_content_region.height)
        return width, height

    def _live_terminals(self) -> list[ShellTerminal]:
        """Shown shell terminals whose command has not finished, oldest first."""
        return [
            terminal
            for terminal in self.query(ShellTerminal)
            if terminal.display and not terminal.is_finalized
        ]

    @property
    def has_live_terminal(self) -> bool:
        return bool(self._live_terminals())

    async def new_terminal(self) -> ShellTerminal:
        """Mount a hidden terminal for the shell, replacing a blank one."""
        for blank in self._live_terminals()[-1:]:
            if blank.state.buffer.is_blank:
                blank.finalize()
                await blank.remove()
        self._terminal_count += 1
        width, height = self.get_terminal_dimensions()
        terminal = ShellTerminal(
            name=f"terminal #{self._terminal_count}",
            size=(width, height),
            get_terminal_dimensions=self.get_terminal_dimensions,
        )
        terminal.display = False
        terminal = await self.post(terminal)
        self.refresh_bindings()
        return terminal

    def focus_terminal(self) -> None:
        for terminal in self._live_terminals()[-1:]:
            terminal.focus()

    async def interrupt_shell(self) -> None:
        """Menu and keyboard interruption share the live terminal's eligibility."""
        if self.has_live_terminal:
            await self.shell.interrupt()
            self.flash_success("Command interrupted")
