"""The user's local PTY for package-owned Pi MCP decisions; no automatic answer."""

from __future__ import annotations

import asyncio

from textual import events
from textual.app import ComposeResult
from textual.css.native import Keyword, NativeDeclaration, Variable
from textual.css.styles import Styles
from ui_theme.scheme import AccentColour, WarningColour
from toad.widgets.acting_button import DismissButton
from toad.native_style import AutoHorizontal, FillHeight
from toad.screens.modal import CenteredDismissibleScreen, SurfacePanel
from toad.widget_actions import PriorityActions
from textual.widgets import Static

from toad.mcp_commands import MCPDecision, MCPSelection
from toad.no_worker import UnitTask
from textual import on
from toad.widgets.terminal import Terminal
from contextlib import AsyncExitStack
from enum import Enum
from typing import Awaitable
from typing import Callable
from agent_comms.execution.native_failures import NativePiUnavailable
from toad.constants import POSIX_PLATFORM
from pathlib import Path
from toad.terminal_execution import PtyProcess
from live_surfaces.terminal.ansi import TerminalState
import codecs
import errno
from toad.mcp_inventory import installed_mcp_command
import os
from toad.mcp_inventory import read_inventory

DECISION_TIMEOUT_SECONDS = 120.0
MAX_DECISION_OUTPUT_BYTES = 128_000


class DecisionOutcome(Enum):
    """Local process outcomes do not establish approval."""

    EXITED_ZERO = "CLI exited zero; check its printed result. Changes apply next Pi turn."
    EXITED_ERROR = "CLI exited nonzero; outcome may be uncertain after a package write. Refresh inventory."
    STALE_SNAPSHOT = "Inventory changed or became unavailable. Action refused before launch; refresh it."
    OUTPUT_LIMIT = "CLI output limit; child stopped. Package outcome may be uncertain; refresh inventory."
    TIMEOUT = "Local decision timed out; child stopped. Package outcome may be uncertain; refresh inventory."
    UNSUPPORTED = "This action is unsupported or on safety hold."
    UNAVAILABLE = "Local PTY/package unavailable. No action launched."
    CONTROLLER_LOST = "Controller disappeared; child stopped. Package outcome may be uncertain."
    UNKNOWN = "CLI failed after spawn; package outcome may be uncertain. Refresh inventory."

    @property
    def message(self) -> str:
        return self.value


class DecisionPanel(SurfacePanel):
    native_theme = (NativeDeclaration.of(Styles.border, Keyword("round"), Variable(WarningColour.name)),)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = "90%"
        self.styles.height = "85%"
        self.styles.padding = (1, 2)


class DecisionStatus(Static):
    """What the package decision is doing, or how it ended."""


class DecisionTerminal(Terminal, FillHeight):
    native_theme = (
        NativeDeclaration.of(Styles.border, Keyword("round"), Variable(AccentColour.name)),
    )


    def consumes_own_key(self, key: str) -> bool:
        return False



class DecisionControls(AutoHorizontal):
    """Its look is its bases."""


class MCPDecisionScreen(PriorityActions, CenteredDismissibleScreen[None]):
    def __init__(
        self,
        selection: MCPSelection,
        command: MCPDecision,
    ) -> None:
        super().__init__()
        self._selection, self._command = selection, command
        self._process: asyncio.Future[PtyProcess] = asyncio.get_running_loop().create_future()
        self._runner: UnitTask | None = None
        self._running = False

    def compose(self) -> ComposeResult:
        with DecisionPanel():
            yield Static(
                "Only the installed Pi MCP package may make this decision. "
                "Inspect its complete display; type its challenge yourself. "
                "Toad never provides an answer. Cancel kills the child, but cannot "
                "undo a package decision already committed; refresh inventory.",
                markup=False,
            )
            yield DecisionStatus(
                "Rechecking the package inventory before launch…",
                markup=False,
            )
            yield DecisionTerminal()
            with DecisionControls():
                yield DismissButton("Cancel / close")

    @on(events.Mount)
    def on_mount(self) -> None:
        self._running = True
        terminal = self.query_one(DecisionTerminal)
        terminal.set_write_to_stdin(self.write_user_input)
        terminal.focus()
        self._runner = asyncio.create_task(self._run_local_action())

    @on(events.ScreenSuspend)
    def _on_screen_suspend(self) -> None:
        super()._on_screen_suspend()
        self._stop()  # A covered modal is not a controlling local terminal.

    @on(events.ScreenResume)
    def _on_screen_resume(self, event: events.ScreenResume) -> None:
        super()._on_screen_resume(event)
        if self._runner is not None and not self._running:
            self.query_one(DecisionStatus).update(
                "Controller hidden; child stopped. A prior package write may have committed. Close and refresh."
            )

    @on(events.Unmount)
    def on_unmount(self) -> None:
        self._stop()

    def _stop(self) -> None:
        self._running = False
        # Visibility revokes the same acquired child. Acquisition registers its
        # exact handles even if visibility changes while spawn is pending;
        # the original resource scope always retires and reaps them.
        self.stop()

    async def _run_local_action(self) -> None:
        terminal = self.query_one(DecisionTerminal)

        async def show(text: str) -> None:
            if text and self._controller_visible():
                await terminal.write(text)

        try:
            outcome = await self.run(
                selection=self._selection,
                command=self._command,
                show=show,
                state=terminal.state,
            )
        except asyncio.CancelledError:
            self.stop()
            raise
        finally:
            terminal.finalize()
        if self._controller_visible():
            self.query_one(DecisionStatus).update(outcome.message)

    def _controller_visible(self) -> bool:
        return self._running and self.is_attached and self.app.screen is self

    def dismiss_control(self) -> None:
        self._stop()
        super().dismiss_control()

    def _accepts_user_input(self, text: str) -> bool:
        return (
            self._controller_visible()
            and self._process.done()
            and not self._process.cancelled()
            and len(text) <= 8_192
        )

    async def write_user_input(self, text: str) -> None:
        """Only Textual's focused terminal key/paste events may call this."""
        if not self._accepts_user_input(text):
            return
        await self._process.result().write(text.encode("utf-8"))

    async def process(self) -> PtyProcess:
        """Borrow the original acquisition, including its retired handles."""
        return await asyncio.shield(self._process)

    async def run(
        self,
        *,
        selection: MCPSelection,
        command: MCPDecision,
        show: Callable[[str], Awaitable[None]],
        state: TerminalState,
    ) -> DecisionOutcome:
        """Recheck the typed package snapshot before a direct exec, then show raw PTY output.

        The return reports a *process outcome*, never approval. On failure,
        no child is started; after spawn all output is human-visible or the child
        is killed at the output cap. The caller must not infer a ledger decision.
        """
        try:
            if not POSIX_PLATFORM or not self._controller_visible():
                return DecisionOutcome.UNAVAILABLE
            if not command.available(selection):
                return DecisionOutcome.UNSUPPORTED
            try:
                node, cli = await asyncio.to_thread(installed_mcp_command)
            except (OSError, ValueError, NativePiUnavailable):
                return DecisionOutcome.UNAVAILABLE
            fresh = await read_inventory(selection.inventory.root)
            if not self._controller_visible() or not selection.matches(fresh):
                return DecisionOutcome.STALE_SNAPSHOT

            env = os.environ.copy()
            env.pop("NODE_OPTIONS", None)
            env.pop("NODE_PATH", None)
            try:
                async with AsyncExitStack() as cleanup:
                    acquired = await PtyProcess.acquire(
                        (str(node), str(cli), *command.apply(selection)),
                        env=env, cwd=str(Path(cli).parent), width=state.width, height=state.height,
                        cleanup=cleanup,
                    )
                    self._process.set_result(acquired)
                    if not self._controller_visible():
                        return DecisionOutcome.CONTROLLER_LOST
                    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                    read_bytes = 0

                    try:
                        async with asyncio.timeout(DECISION_TIMEOUT_SECONDS):
                            while self._controller_visible():
                                try:
                                    data = await acquired.reader.read(4096)
                                except OSError as error:
                                    if error.errno != errno.EIO:
                                        raise
                                    data = b""  # POSIX EOF on the original master.
                                if not data:
                                    break
                                read_bytes += len(data)
                                if read_bytes > MAX_DECISION_OUTPUT_BYTES:
                                    acquired.kill()
                                    return DecisionOutcome.OUTPUT_LIMIT
                                if rendered := decoder.decode(data):
                                    await show(rendered)
                            if not self._controller_visible():
                                return DecisionOutcome.CONTROLLER_LOST
                            await show(decoder.decode(b"", final=True))
                    except TimeoutError:
                        return DecisionOutcome.TIMEOUT
                    original = await asyncio.wait_for(acquired.child.wait(), 2.0)
                    return DecisionOutcome.EXITED_ZERO if original.successful else DecisionOutcome.EXITED_ERROR

            except OSError, TimeoutError:
                return (DecisionOutcome.UNKNOWN if self._process.done() and not self._process.cancelled()
                        else DecisionOutcome.UNAVAILABLE)
        finally:
            if not self._process.done():
                self._process.cancel()

    def stop(self) -> None:
        """Revoke this SAME identity-bound child; its original scope reaps it."""
        if self._process.done() and not self._process.cancelled():
            self._process.result().kill()
