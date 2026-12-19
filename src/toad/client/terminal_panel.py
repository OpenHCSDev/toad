"""Toolkit-neutral interactive PTY terminal sidebar panel over ``TerminalExecution``.

Both Qt's ``QtTerminalPanel`` and Textual's ``TerminalPanel`` inherit ``TerminalPanelView``
so shell spawning, PTY I/O, resizing, interrupt/restart, and ANSI screen text projection
live in one shared owner with zero frontend duplication.
"""

from __future__ import annotations

from abc import abstractmethod
from pathlib import Path
from typing import ClassVar

from agent_comms.transport.terminal_wire import TerminalGeometry
from toad.client.connection import CoreConnection
from live_surfaces.projection import SurfaceRepaint
from live_surfaces.terminal import ansi
from live_surfaces.terminal.keys import typed
from toad.terminal_execution import (
    TerminalOutput,
    ExecutionPresenter,
    TerminalScreen,
)


class ClippedViewportRepaint(SurfaceRepaint):
    """Clamp surface row damage to the visible viewport window once for both frontends."""

    @property
    @abstractmethod
    def first_row(self) -> int: ...

    @property
    @abstractmethod
    def visible_row_count(self) -> int: ...

    @abstractmethod
    def repaint_visible(self, offset: int, count: int) -> None: ...

    def repaint_rows(self, start: int, stop: int) -> None:
        first = self.first_row
        top = max(start, first)
        bottom = min(stop, first + self.visible_row_count)
        if top < bottom:
            self.repaint_visible(top - first, bottom - top)


class TerminalPanelView(ExecutionPresenter):
    """Shared PTY session controller for a checkout's embedded terminal panel."""

    screen_view: TerminalScreen
    _state: ansi.TerminalState
    keys_label: ClassVar[str] = "Keys"
    keys_help: ClassVar[str] = r"Send <Esc>, <C-c>, <CR> or \n without adding Enter."

    def init_terminal_view(self, checkout: Path) -> None:
        self._checkout: Path = Path(checkout)
        self._execution: TerminalOutput | None = None
        self._write_stdin = None
        self._cols: int = ansi.TerminalState.DEFAULT_WIDTH
        self._rows: int = ansi.TerminalState.DEFAULT_HEIGHT

    @property
    @abstractmethod
    def terminal_connection(self) -> CoreConnection: ...

    @property
    def checkout_path(self) -> Path:
        return self._checkout

    @property
    def execution(self) -> TerminalOutput | None:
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

    def bind_screen_input(self) -> None:
        pass

    @property
    def can_project_screen(self) -> bool:
        return True

    def present_execution(self, damage: ansi.TerminalDamage) -> None:
        """Schedule the native viewport using shared styled rows and document damage."""
        self.screen_view.set_state(self._state)
        self.bind_screen_input()
        if self.can_project_screen:
            self.screen_view.project_state(damage)

    async def start_shell(self) -> None:
        if self._execution is not None:
            return
        execution = self.terminal_connection.shell_output(
            self._checkout, TerminalGeometry(self._cols, self._rows),
        )
        await self.start_terminal(execution)
        self.present_terminal_header(f"{self._checkout.name} · shell")

    async def start_terminal(self, execution: TerminalOutput) -> None:
        """Attach an existing original operation without choosing its transport again."""
        if self._execution is not None:
            return
        self._execution = execution
        execution.attach(self)
        await execution.start()
        self.resize_terminal(self._cols, self._rows)

    async def restart_shell(self) -> None:
        await self.close_shell()
        await self.start_shell()

    async def close_shell(self) -> None:
        execution, self._execution = self._execution, None
        self._write_stdin = None
        if execution is not None:
            await execution.close()

    async def send_input(self, data: str) -> None:
        if self._execution is None:
            await self.start_shell()
        if self._execution is not None:
            await self._execution.write_stdin(data)

    async def send_line(self, text: str) -> None:
        await self.send_input(text + "\r")

    async def send_keys(self, text: str) -> None:
        await self.send_input(typed(text))

    async def send_interrupt(self) -> None:
        await self.send_input("\x03")

    def resize_terminal(self, cols: int, rows: int) -> None:
        self._cols = max(1, cols)
        self._rows = max(1, rows)
        if self._execution is not None:
            self._execution.update_size(self._cols, self._rows)

    @staticmethod
    def header_columns(width: int, control_widths: tuple[int, ...], gap: int) -> int:
        """Keep all controls in one row only when their measured widths fit."""
        required = sum(control_widths) + gap * (len(control_widths) - 1)
        return len(control_widths) if required <= width else 1

    def present_terminal_header(self, text: str) -> None:
        """Render the checkout/shell status header in the concrete frontend widget."""
