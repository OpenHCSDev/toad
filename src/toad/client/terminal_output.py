"""Remote terminal output retains Core's original I/O owner."""

from __future__ import annotations

import asyncio
from contextlib import AbstractAsyncContextManager
from functools import cached_property
from typing import Self

from agent_comms.execution.child_process import join_retirement
from agent_comms.transport.remote_core import ConnectorClient
from agent_comms.transport.terminal_client import TerminalClient
from agent_comms.transport.terminal_opening import TerminalOpening
from agent_comms.transport.terminal_wire import (
    ExitedTerminalOutput,
    TerminalGeometry,
    TextTerminalOutput,
)
from live_surfaces.terminal import ansi
from metaclass_registry.mro_dispatch import MroDispatch, handles
from toad.terminal_execution import TerminalCompletion, TerminalOutput


class RemoteTerminalOutput(TerminalOutput, MroDispatch):
    """Present Core's original typed terminal; never launch a local command."""

    session: TerminalClient

    def __init__(
        self, source: AbstractAsyncContextManager[TerminalClient], *, width: int, height: int,
    ):
        self._source = source
        self.init_terminal_output(width=width, height=height)
        loop = asyncio.get_running_loop()
        self._ready: asyncio.Future[None] = loop.create_future()
        self._completion: asyncio.Future[TerminalCompletion] = loop.create_future()
        self._io = asyncio.TaskGroup()

    @classmethod
    def for_opening(cls, connector: ConnectorClient, opening: TerminalOpening) -> Self:
        """The opening supplies both its transport and its original screen size."""
        return cls(
            connector.native_terminal(opening),
            width=opening.geometry.width, height=opening.geometry.height,
        )

    @cached_property
    def _task(self) -> asyncio.Task[TerminalCompletion]:
        task = asyncio.create_task(self._read(), name=type(self).__name__)
        task.add_done_callback(self._settle_startup)
        return task

    def _settle_startup(self, task: asyncio.Task[TerminalCompletion]) -> None:
        if task.cancelled() and not self._ready.done():
            self._ready.cancel()

    def begin_transport(self) -> asyncio.Future[None]:
        _ = self._task
        return self._ready

    async def _read(self) -> TerminalCompletion:
        try:
            async with self._source as self.session, self._io:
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

    @handles(TextTerminalOutput)
    async def _text(self, output: TextTerminalOutput) -> None:
        data = output.text.encode("utf-8")
        self._record_output(data)
        self.project(await self.state.write_bytes(data))

    @handles(ExitedTerminalOutput)
    async def _exited(self, output: ExitedTerminalOutput) -> None:
        self.project(await self.state.write_bytes(b"", final=True))
        self._completion.set_result(TerminalCompletion.capture(output.outcome))

    async def write_transport(self, data: bytes):
        # The remote wire admits UTF-8 text; malformed input fails at this boundary.
        value = data.decode("utf-8")
        await self._ready
        await self._io.create_task(self.session.write(value))
        return len(data)

    def resize_transport(self, width: int, height: int) -> None:
        if self._ready.done() and not self._task.done():
            self._io.create_task(self.session.resize(TerminalGeometry(width, height)))

    async def wait(self) -> TerminalCompletion:
        return await asyncio.shield(self._task)

    async def close_transport(self) -> None:
        await join_retirement(asyncio.create_task(self._retire()))

    async def _retire(self) -> None:
        if not self._task.done():
            self._task.cancel()
        # The original task retains the outcome or error; close only joins it.
        await asyncio.gather(self._task, return_exceptions=True)
