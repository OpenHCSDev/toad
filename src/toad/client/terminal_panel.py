"""Toolkit-neutral interactive PTY terminal sidebar panel over ``TerminalExecution``.

Both Qt's ``QtTerminalPanel`` and Textual's ``TerminalPanel`` inherit ``TerminalPanelView``
so shell spawning, PTY I/O, resizing, interrupt/restart, and ANSI screen text projection
live in one shared owner with zero frontend duplication.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path
import shlex

from toad import ansi
from toad.terminal_environment import TerminalEnvironment
from toad.terminal_execution import Command, TerminalExecution


class TerminalPanelView:
    """Shared PTY session controller for a checkout's embedded terminal panel."""

    def init_terminal_view(self, checkout: Path) -> None:
        self._checkout: Path = Path(checkout)
        self._execution: TerminalExecution | None = None
        self._state: ansi.TerminalState | None = None
        self._write_stdin = None
        self._attached: bool = False
        self._cols: int = 80
        self._rows: int = 24

    @property
    def is_attached(self) -> bool:
        return self._attached

    @property
    def checkout_path(self) -> Path:
        return self._checkout

    @property
    def execution(self) -> TerminalExecution | None:
        return self._execution

    def set_checkout(self, checkout: Path) -> bool:
        resolved = Path(checkout)
        if resolved == self._checkout:
            return False
        self._checkout = resolved
        return True

    def set_state(self, state: ansi.TerminalState) -> None:
        self._state = state

    def set_write_to_stdin(self, writer) -> None:
        self._write_stdin = writer

    def present_execution(self, damage: ansi.TerminalDamage) -> None:
        del damage
        self.present_terminal_text(self.rendered_text())

    def rendered_text(self) -> str:
        """Flatten scrollback + active ANSI screen lines into plain terminal text."""
        if self._state is None:
            return ""
        lines: list[str] = []
        scrollback = getattr(self._state, "scrollback_buffer", None)
        if scrollback is not None:
            lines.extend(line.content.plain for line in scrollback.lines)
        lines.extend(line.content.plain for line in self._state.buffer.lines)
        while lines and not lines[-1].strip():
            lines.pop()
        return "\n".join(lines)

    def make_shell_command(self) -> Command:
        shell = TerminalEnvironment.login_shell(os.environ)
        env = TerminalEnvironment.for_child(os.environ)
        return Command(
            f"exec {shlex.quote(shell)} -i",
            env,
            str(self._checkout),
            shell=shell,
        )

    async def start_shell(self) -> None:
        if self._execution is not None:
            return
        self._attached = True
        execution = TerminalExecution(
            self.make_shell_command(),
            width=self._cols,
            height=self._rows,
        )
        self._execution = execution
        execution.attach(self)
        await execution.start()
        self.present_terminal_header(f"{self._checkout.name} · {Path(execution.command.shell).name}")

    async def restart_shell(self) -> None:
        await self.close_shell()
        await self.start_shell()

    async def close_shell(self) -> None:
        self._attached = False
        execution, self._execution = self._execution, None
        self._write_stdin = None
        if execution is not None:
            await execution.close()

    async def send_input(self, data: str) -> None:
        if self._execution is None:
            await self.start_shell()
        if self._execution is not None:
            await self._execution.write_stdin(data)

    async def send_interrupt(self) -> None:
        await self.send_input("\x03")

    def resize_terminal(self, cols: int, rows: int) -> None:
        self._cols = max(20, cols)
        self._rows = max(6, rows)
        if self._execution is not None:
            self._execution.update_size(self._cols, self._rows)

    def present_terminal_header(self, text: str) -> None:
        """Render the checkout/shell status header in the concrete frontend widget."""

    def present_terminal_text(self, text: str) -> None:
        """Render updated terminal output in the concrete frontend widget."""
