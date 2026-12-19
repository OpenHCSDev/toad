"""Native provider login uses Core's verified invocation and the existing PTY owner."""
from __future__ import annotations

import re


import asyncio
from abc import abstractmethod

from toad.terminal_execution import TerminalOutput
from toad.client.terminal_panel import TerminalPanelView




class ProviderLoginTerminalView(TerminalPanelView):
    """Both native terminal widgets attach the same original login output owner."""

    title = "Connect a provider"

    def init_provider_login(self, execution: TerminalOutput) -> None:
        self._login_execution = execution

    async def start_shell(self) -> None:
        await self.start_terminal(self._login_execution)
        self.present_terminal_header(self.title)

    @abstractmethod
    def focus_terminal_surface(self) -> None: ...

    _URL_PATTERN = re.compile(r"https?://[^\s<>'\"`]+")

    def latest_url(self) -> str | None:
        """Return the most recent unwrapped HTTP(S) URL rendered in the login terminal."""
        state = self._state
        if state is None or state.row_count == 0:
            return None
        lines: list[str] = []
        current_line_no: int | None = None
        chunks: list[str] = []
        for idx in range(state.row_count):
            row = state.row(idx)
            if row.line_number != current_line_no:
                if chunks:
                    lines.append("".join(chunks))
                current_line_no = row.line_number
                chunks = [row.content.plain]
            else:
                chunks.append(row.content.plain)
        if chunks:
            lines.append("".join(chunks))
        found: str | None = None
        for line in lines:
            for match in self._URL_PATTERN.finditer(line):
                found = match.group(0).rstrip(".,);:]")
        return found

    async def wait_login(self) -> int:
        outcome = await self._login_execution.wait()
        return outcome.return_code


class ProviderLoginModal:
    """Retain the login PTY until its original outcome, or close it when dismissed."""

    terminal: ProviderLoginTerminalView

    def init_login_modal(self) -> None:
        self._login_task: asyncio.Task[int] | None = None

    def _dismissed(self) -> None:
        if self._login_task is not None:
            self._login_task.cancel()

    @abstractmethod
    async def open_login_modal(self) -> None: ...

    @abstractmethod
    def close_login_modal(self) -> None: ...

    async def run_login_modal(self) -> int:
        self._login_task = asyncio.current_task()
        try:
            await self.open_login_modal()
            await self.terminal.start_shell()
            self.terminal.focus_terminal_surface()
            return await self.terminal.wait_login()
        finally:
            self._login_task = None
            await self.terminal.close_shell()
            self.close_login_modal()
