"""Native provider login uses Core's verified invocation and the existing PTY owner."""
from __future__ import annotations

import re

from typing import Any

import asyncio
from abc import abstractmethod
from collections.abc import Mapping
from functools import cached_property
import shlex

from agent_comms.execution.child_process import join_retirement
from agent_comms.execution.login import LoginInvocation
from agent_comms.execution.provider_account import (
    DEFAULT_PROVIDER_ACCOUNT,
    LoginAction,
    ProviderAccount,
    SignInAction,
)
from agent_comms.transport.remote_core import ConnectorClient
from agent_comms.transport.provider_login_client import ProviderLoginClient
from agent_comms.transport.provider_login_wire import (
    ExitedLoginOutput,
    LoginGeometry,
    OpenProviderLogin,
    TextLoginOutput,
)
from live_surfaces.terminal import ansi
from metaclass_registry.mro_dispatch import MroDispatch, handles
from toad.terminal_execution import Command, TerminalCompletion, TerminalOutput
from toad.client.terminal_panel import TerminalPanelView


class ProviderLoginPresentation:
    """Native presentations of the connection's local or hosted provider login."""

    @abstractmethod
    async def run_provider_login(
        self,
        *,
        provider: str = "",
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> int: ...

    @abstractmethod
    async def present_provider_login(self, execution: TerminalOutput) -> int: ...

    async def run_remote_provider_login(
        self,
        connector: ConnectorClient,
        *,
        provider: str = "",
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> int:
        geometry = LoginGeometry(ansi.TerminalState.DEFAULT_WIDTH, ansi.TerminalState.DEFAULT_HEIGHT)
        opening = OpenProviderLogin(provider, geometry, account=account, action=action)
        async with connector.provider_login(opening) as session:
            execution = RemoteProviderLoginOutput(
                session, width=geometry.width, height=geometry.height,
            )
            try:
                return await self.present_provider_login(execution)
            finally:
                # A native view may already have dropped its attachment while closing.
                # The connector still outlives retirement of the original I/O owner.
                await execution.close()


class ProviderLoginHost:
    """Local Core runs login locally; a remote connection overrides the hosting choice."""

    async def connect_provider(
        self,
        presentation: ProviderLoginPresentation,
        *,
        provider: str = "",
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> int:
        return await presentation.run_provider_login(
            provider=provider, account=account, action=action,
        )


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
        self._running: asyncio.Task[int] | None = None

    def _dismissed(self) -> None:
        if self._running is not None:
            self._running.cancel()

    @abstractmethod
    async def open_login_modal(self) -> None: ...

    @abstractmethod
    def close_login_modal(self) -> None: ...

    async def run_login_modal(self) -> int:
        self._running = asyncio.current_task()
        try:
            await self.open_login_modal()
            await self.terminal.start_shell()
            self.terminal.focus_terminal_surface()
            return await self.terminal.wait_login()
        finally:
            self._running = None
            await self.terminal.close_shell()
            self.close_login_modal()


class NativeProviderLoginCommand(Command):
    """Login's stripped environment is complete; never restore the launching thread's state."""

    @classmethod
    def prepare(
        cls,
        cwd: str,
        *,
        provider: str = "",
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> NativeProviderLoginCommand:
        action_cls = LoginAction.member_named(action) if action else SignInAction
        invocation = LoginInvocation.prepare(provider, account=account, action=action_cls)
        return cls(shlex.join(invocation.command), invocation.env, cwd, shell="/bin/sh")

    def environment(self) -> Mapping[str, str]:
        return self.env


class RemoteProviderLoginOutput(TerminalOutput, MroDispatch):
    """Present Core's original typed terminal; never launch a local command."""

    def __init__(self, session: ProviderLoginClient, *, width: int, height: int):
        self.session = session
        self.init_terminal_output(width=width, height=height)
        loop = asyncio.get_running_loop()
        self._ready: asyncio.Future[None] = loop.create_future()
        self._completion: asyncio.Future[TerminalCompletion] = loop.create_future()
        self._io = asyncio.TaskGroup()

    @cached_property
    def _task(self) -> asyncio.Task[TerminalCompletion]:
        task = asyncio.create_task(self._read(), name=type(self).__name__)
        task.add_done_callback(self._settle_startup)
        return task

    def _settle_startup(self, task: asyncio.Task[TerminalCompletion]) -> None:
        if task.cancelled() and not self._ready.done():
            self._ready.cancel()

    def begin_transport(self) -> asyncio.Future[Any]:
        _ = self._task
        return self._ready

    async def _read(self) -> TerminalCompletion:
        try:
            async with self._io:
                self._ready.set_result(None)
                async for output in self.session.outputs():
                    await self.dispatch(output)
            return self._completion.result()
        except BaseException as error:
            if not self._ready.done():
                self._ready.set_exception(error)
            raise
        finally:
            self.state.show_cursor = False
            asyncio.get_running_loop().call_soon(self.project, ansi.WholeTerminal())

    @handles(TextLoginOutput)
    async def _text(self, output: TextLoginOutput) -> None:
        data = output.text.encode("utf-8")
        self._record_output(data)
        self.project(await self.state.write_bytes(data))

    @handles(ExitedLoginOutput)
    async def _exited(self, output: ExitedLoginOutput) -> None:
        self.project(await self.state.write_bytes(b"", final=True))
        self._completion.set_result(TerminalCompletion.capture(output.outcome))

    async def write_stdin(self, text: str | bytes, hide_echo: bool = False):
        # The remote wire admits text, unlike the local PTY's byte input.
        value = text.decode("utf-8") if isinstance(text, bytes) else text
        await self._io.create_task(self.session.write(value))
        return len(value.encode("utf-8"))

    def resize_transport(self, width: int, height: int) -> None:
        if self._ready.done() and not self._task.done():
            self._io.create_task(self.session.resize(LoginGeometry(width, height)))

    async def wait(self) -> TerminalCompletion:
        return await asyncio.shield(self._task)

    async def close_transport(self) -> None:
        await join_retirement(asyncio.create_task(self._retire()))

    async def _retire(self) -> None:
        if not self._task.done():
            self._task.cancel()
        # The original task retains the outcome or error; close only joins it.
        await asyncio.gather(self._task, return_exceptions=True)
