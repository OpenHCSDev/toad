"""The conversation part that owns the shell process and the terminals showing it."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from itertools import filterfalse
from operator import attrgetter
from typing import Awaitable, Callable

from textual import on
from textual.reactive import var
from textual.widget import Widget

from toad.agent_surface import AttachedSurfaceBinding
from toad.shell import Shell
from toad.widgets.shell_terminal import ShellTerminal
from toad.widgets.terminal import Terminal


class TerminalShellHost(Widget):
    """Owns one shell process, the terminals that show it, and their counts."""

    _shell: var[Shell | None] = var(None)

    # Supplied by the concrete conversation further down the MRO.
    working_directory: str
    post: Callable[[Widget], Awaitable[Widget]]
    flash_success: Callable[[str], None]

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._focusable_terminals: list[Terminal] = []
        self._terminal_count = 0
        self._shell_count = 0

    @property
    def shell(self) -> Shell:
        """The live shell, started in the working directory when none is running."""
        if self._shell is None or self._shell.is_finished:
            self._shell = Shell(
                self.working_directory,
                terminal_size=self.get_terminal_dimensions(),
                shell=self.app.settings.shell.command,
                start=self.app.settings.shell.command_start,
            )
            self._shell.start(AttachedSurfaceBinding(self, self._shell.events))
        return self._shell

    async def adopt_shell(self, shell: Shell) -> None:
        """Show a shell this view did not start, such as one kept while detached."""
        self._shell = shell
        await shell.attach(AttachedSurfaceBinding(self, shell.events))

    async def release_shell(self) -> Shell | None:
        """Hand the running shell back to its keeper; this view stops showing it."""
        shell, self._shell = self._shell, None
        if shell is not None:
            await shell.detach()
        return shell

    async def change_shell_directory(self, path: str) -> None:
        if self._shell is not None and not self._shell.is_finished:
            with suppress(TimeoutError):
                async with asyncio.timeout(2):
                    await self._shell.change_directory(path)

    @property
    def shell_directory_pending(self) -> bool:
        """The shell asked to change directory and has not reported arriving."""
        return self._shell is not None and self._shell.pending_directory is not None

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

    @property
    def _terminal(self) -> Terminal | None:
        """The last displayed terminal that has not finished."""
        self._focusable_terminals[:] = filterfalse(
            attrgetter("is_finalized"), self._focusable_terminals
        )
        for terminal in reversed(self._focusable_terminals):
            if terminal.display:
                return terminal
        return None

    def add_focusable_terminal(self, terminal: Terminal) -> None:
        if not terminal.is_finalized:
            self._focusable_terminals.append(terminal)

    def forget_terminal(self, terminal: Terminal) -> None:
        if terminal in self._focusable_terminals:
            self._focusable_terminals.remove(terminal)

    async def new_terminal(self) -> ShellTerminal:
        """Mount a hidden terminal for the shell, replacing a blank one."""
        if (terminal := self._terminal) is not None and terminal.state.buffer.is_blank:
            terminal.finalize()
            await terminal.remove()
        self._terminal_count += 1
        width, height = self.get_terminal_dimensions()
        terminal = ShellTerminal(
            name=f"terminal #{self._terminal_count}",
            size=(width, height),
            get_terminal_dimensions=self.get_terminal_dimensions,
        )
        terminal.display = False
        terminal = await self.post(terminal)
        self.add_focusable_terminal(terminal)
        self.refresh_bindings()
        return terminal

    @property
    def terminal_action_state(self) -> bool | None:
        return None if self._terminal is None else True

    def focus_terminal(self) -> None:
        if (terminal := self._terminal) is not None:
            terminal.focus()

    async def interrupt_shell(self) -> None:
        """Menu and keyboard interruption share the live terminal's eligibility."""
        if self.terminal_action_state:
            await self.shell.interrupt()
            self.flash_success("Command interrupted")
