"""Owns the original PTY and its outcomes; mounted views only display them."""

from __future__ import annotations

from typing import Any

import asyncio
import os
import shlex
import signal
from abc import abstractmethod
from collections import deque
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from collections.abc import Mapping

from acp import schema as protocol
from agent_comms.execution.child_outcome import (
    ChildOutcome,
    ExitedOutcome,
    SignaledOutcome,
)
from agent_comms.execution.child_process import join_retirement
from agent_comms.execution.pty_process import PtyProcess
from live_surfaces.subscriptions import SurfaceSubscriptions
from metaclass_registry.declared_family import DeclaredFamily
from metaclass_registry.mro_dispatch import MroDispatch, handles

from live_surfaces.terminal import ansi
from toad.shell_read import shell_read
from toad.terminal_environment import for_child, login_shell


@dataclass
class Command:
    """A command and corresponding environment."""

    script: str
    """One compiled shell invocation; never reclassified from its text."""
    env: Mapping[str, str]
    """Environment variables."""
    cwd: str | None
    """Current working directory."""
    shell: str = field(default_factory=lambda: login_shell(os.environ), kw_only=True)
    """Original launch shell; catalog scripts explicitly select /bin/sh."""

    @classmethod
    def for_script(cls, script: str, *, env: Mapping[str, str] | None = None, cwd: str | None = None) -> Command:
        """Catalog shell scripts use the standard shell and terminal environment."""
        return cls(script, for_child(os.environ) | (env or {}), cwd, shell="/bin/sh")

    @classmethod
    def for_argv(cls, command: str, args: list[str], *, env: Mapping[str, str], cwd: str) -> Command:
        """Compile ACP executable/arguments exactly once at its typed boundary."""
        return cls(shlex.join([command, *args]), env, cwd)

    def environment(self) -> Mapping[str, str]:
        return os.environ | self.env

    @property
    def shell_command(self) -> tuple[str, str, str]:
        return self.shell, "-c", self.script

    def __str__(self) -> str:
        return self.script


class TerminalOutcome(DeclaredFamily, affix="TerminalOutcome"):
    finished = False
    successful = False

    @property
    def return_code(self) -> int | None:
        return None  # No POSIX completion yet; derived, never retained in a view.

    def exit_status(self) -> protocol.TerminalExitStatus | None:
        return None  # Official ACP absence, never an internal lifecycle field.


class RunningTerminalOutcome(TerminalOutcome):
    """The original execution task has not returned a completion witness."""


class UnstartedTerminalOutcome(TerminalOutcome):
    """The original execution has not acquired a job yet."""


class RetiredTerminalOutcome(TerminalOutcome):
    """Acquisition was revoked before any command could start."""

    finished = True


class TerminalCompletion(TerminalOutcome):
    finished = True

    @abstractmethod
    def wait_response(self) -> protocol.WaitForTerminalExitResponse: ...

    @property
    @abstractmethod
    def return_code(self) -> int: ...

    @property
    @abstractmethod
    def label(self) -> str: ...

    @classmethod
    def capture(cls, original: ChildOutcome) -> TerminalCompletion:
        # Existing child owner decodes the operating system once. The
        # terminal projection retains that ORIGINAL rich value, never scalars.
        return _TerminalCompletionDecoder(original).completion


@dataclass(frozen=True)
class ExitedTerminalOutcome(TerminalCompletion):
    original: ExitedOutcome

    @property
    def successful(self) -> bool:
        return self.original.successful

    @property
    def label(self) -> str:
        return str(self.original.code)

    @property
    def return_code(self) -> int:
        return self.original.code

    def exit_status(self):
        return protocol.TerminalExitStatus(exit_code=self.original.code)

    def wait_response(self):
        return protocol.WaitForTerminalExitResponse(exit_code=self.original.code)


@dataclass(frozen=True)
class SignaledTerminalOutcome(TerminalCompletion):
    original: SignaledOutcome

    @property
    def label(self) -> str:
        return signal.Signals(self.original.signal_number).name

    @property
    def return_code(self) -> int:
        return -self.original.signal_number

    def exit_status(self):
        return protocol.TerminalExitStatus(signal=self.label)

    def wait_response(self):
        return protocol.WaitForTerminalExitResponse(signal=self.label)


class _TerminalCompletionDecoder(MroDispatch):
    """Typed original POSIX members enter the terminal family at acquisition."""

    completion: TerminalCompletion

    def __init__(self, original: ChildOutcome):
        self.dispatch_sync(original)

    @handles(ExitedOutcome)
    def exited(self, original: ExitedOutcome):
        self.completion = ExitedTerminalOutcome(original)

    @handles(SignaledOutcome)
    def signaled(self, original: SignaledOutcome):
        self.completion = SignaledTerminalOutcome(original)


@dataclass(frozen=True)
class FailedTerminalOutcome(TerminalOutcome):
    error: BaseException
    finished = True


@dataclass(frozen=True)
class ToolState:
    output: str
    truncated: bool
    outcome: TerminalOutcome

    def response(self):
        return protocol.TerminalOutputResponse(
            output=self.output, truncated=self.truncated, exit_status=self.outcome.exit_status()
        )


class TerminalOperation(DeclaredFamily, affix="TerminalOperation"):
    def retire(self) -> TerminalOperation:
        return self

    @abstractmethod
    def outcome(self) -> TerminalOutcome: ...

    def kill(self) -> None:
        pass

    def resize(self, width: int, height: int):
        pass

    async def write(self, data: bytes):
        return 0

    async def close(self):
        pass

    async def wait(self) -> TerminalCompletion:
        raise RuntimeError("Terminal execution has not started")

    async def process(self) -> PtyProcess:
        raise RuntimeError("Terminal execution has no acquired PTY")

    @abstractmethod
    def start(self, execution) -> ActiveTerminalOperation: ...


class NewTerminalOperation(TerminalOperation):
    def outcome(self):
        return UnstartedTerminalOutcome()

    def retire(self):
        return RetiredTerminalOperation()

    def start(self, execution):
        ready = asyncio.get_running_loop().create_future()
        task = asyncio.create_task(execution.run(ready), name=type(execution).__name__)
        operation = ActiveTerminalOperation(task, ready)
        task.add_done_callback(operation.settle_startup)
        return operation


class RetiredTerminalOperation(TerminalOperation):
    def outcome(self):
        return RetiredTerminalOutcome()

    def start(self, execution):
        raise RuntimeError("Terminal execution was retired before startup")


@dataclass(frozen=True)
class ActiveTerminalOperation(TerminalOperation):
    task: asyncio.Task[TerminalCompletion]
    ready: asyncio.Future[PtyProcess]

    def start(self, execution):
        raise RuntimeError("Terminal execution already started")

    def settle_startup(self, task: asyncio.Task[TerminalCompletion]):
        # A cancelled task may never enter run(), so its original cancellation
        # must settle the startup waiter too. Entered failures settle in run().
        if task.cancelled() and not self.ready.done():
            self.ready.cancel()

    def outcome(self):
        if not self.task.done():
            return RunningTerminalOutcome()
        if self.task.cancelled():
            return FailedTerminalOutcome(asyncio.CancelledError())
        try:
            return self.task.result()
        except BaseException as error:
            return FailedTerminalOutcome(error)

    def resize(self, width: int, height: int):
        if self.ready.done() and not self.task.done():
            self.ready.result().resize(width, height)

    async def write(self, data: bytes):
        if self.ready.done() and not self.task.done():
            return await self.ready.result().write(data)
        return 0

    def kill(self) -> None:
        if self.task.done():
            return
        if not self.ready.done():
            self.task.cancel()
            return
        self.ready.result().kill()

    async def wait(self):
        # Cancellation of an ACP waiter is not command cancellation.
        return await asyncio.shield(self.task)

    async def process(self):
        return await asyncio.shield(self.ready)

    async def close(self):
        await join_retirement(asyncio.create_task(self.retire_task()))

    async def retire_task(self):
        if self.task.done():
            await asyncio.gather(self.task, return_exceptions=True)
            return
        if not self.ready.done():
            self.task.cancel()
        else:
            await self.ready.result().close()
        # Original execution failure belongs to task/outcome; joining does not
        # consume a second success/failure state or suppress cleanup failure.
        await asyncio.gather(self.task, return_exceptions=True)


class SurfaceAttacher:
    """Contract for a controller or shell that attaches to a surface binding."""

    def attach(self, binding):
        raise NotImplementedError


class ResizableTerminal:
    """Contract for a terminal surface or execution whose grid size can be updated."""

    def update_size(self, width: int, height: int) -> None:
        raise NotImplementedError


class ExecutionPresenter:
    """Contract for a terminal view that presents a terminal state and incremental damage."""

    def set_state(self, state: ansi.TerminalState) -> None:
        pass

    def set_write_to_stdin(self, write) -> None:
        pass

    def present_execution(self, damage: ansi.TerminalDamage) -> None:
        raise NotImplementedError


class TerminalOutput(ResizableTerminal, SurfaceSubscriptions):
    """ANSI state and retained output shared by local and Core-hosted terminals."""

    def init_terminal_output(
        self,
        output_byte_limit: int | None = None,
        *,
        width: int = ansi.TerminalState.DEFAULT_WIDTH,
        height: int = ansi.TerminalState.DEFAULT_HEIGHT,
        state: ansi.TerminalState | None = None,
    ) -> None:
        self._output_byte_limit = output_byte_limit
        self._output: deque[bytes] = deque()
        self._bytes_read = 0
        self._output_bytes_count = 0
        # An existing ANSI resource retains prefixes and sequential command output.
        self.state = ansi.TerminalState(self.write_stdin, width=width, height=height) if state is None else state

    @abstractmethod
    async def write_stdin(self, text: str | bytes, hide_echo: bool = False):
        """Send terminal input through its original transport."""

    async def start(self) -> None:
        """Attach to the original terminal operation."""
        ready = self.begin_transport()
        self.state.bind_stdin(self.write_stdin)
        self.state.show_cursor = True
        await asyncio.shield(ready)

    @abstractmethod
    def begin_transport(self) -> asyncio.Future[Any]:
        """Start or ensure the underlying transport and return its readiness future."""

    @abstractmethod
    async def wait(self) -> TerminalCompletion:
        """Read the original child outcome after output and pending I/O finish."""

    async def close(self) -> None:
        """Retire this attachment and its accepted I/O."""
        self.close_subscriptions()
        await self.close_transport()

    @abstractmethod
    async def close_transport(self) -> None:
        """Retire the underlying transport after subscriptions close."""

    def update_size(self, width: int, height: int) -> None:
        """Resize the original terminal and its ANSI projection."""
        self.state.update_size(width, height)
        self.resize_transport(width, height)
        self.project(ansi.WholeTerminal())

    @abstractmethod
    def resize_transport(self, width: int, height: int) -> None:
        """Propagate a terminal resize to the underlying transport."""

    def attach(self, terminal):
        terminal.set_state(self.state)
        terminal.set_write_to_stdin(self.write_stdin)
        self.subscribe(terminal)
        terminal.present_execution(ansi.WholeTerminal())

    def detach(self, terminal):
        self.unsubscribe(terminal)

    def project(self, damage: ansi.TerminalDamage):
        for terminal in self.subscribers:
            if terminal.is_attached:
                terminal.present_execution(damage)

    def _record_output(self, data: bytes) -> None:
        """Retain output chunks under the configured byte ceiling."""
        self._output.append(data)
        self._output_bytes_count += len(data)
        self._bytes_read += len(data)
        if self._output_byte_limit is None:
            return
        while self._output_bytes_count > self._output_byte_limit and self._output:
            oldest_bytes = self._output[0]
            oldest_bytes_count = len(oldest_bytes)
            if self._output_bytes_count - oldest_bytes_count < self._output_byte_limit:
                break
            self._output.popleft()
            self._output_bytes_count -= oldest_bytes_count

    def get_output(self) -> tuple[str, bool]:
        """Decode retained bytes without splitting the leading UTF-8 code point."""
        output_bytes = b"".join(self._output)
        truncated = self._bytes_read > len(output_bytes)
        if self._output_byte_limit is not None and len(output_bytes) > self._output_byte_limit:
            truncated = True
            output_bytes = output_bytes[len(output_bytes) - self._output_byte_limit :]
            for offset, byte_value in enumerate(output_bytes):
                if (byte_value & 0b11000000) != 0b10000000:
                    if offset:
                        output_bytes = output_bytes[offset:]
                    break
            else:
                output_bytes = b""
        return output_bytes.decode("utf-8", "replace"), truncated


class TerminalExecution(TerminalOutput):
    """One ANSI/output owner and one acquired operation, independent of views."""

    def __init__(
        self,
        command: Command,
        output_byte_limit: int | None = None,
        *,
        width: int = ansi.TerminalState.DEFAULT_WIDTH,
        height: int = ansi.TerminalState.DEFAULT_HEIGHT,
        state: ansi.TerminalState | None = None,
    ):
        self._command = command
        self.operation: TerminalOperation = NewTerminalOperation()
        self.init_terminal_output(output_byte_limit, width=width, height=height, state=state)

    @property
    def command(self):
        return self._command

    @property
    def tool_state(self):
        output, truncated = self.get_output()
        return ToolState(output, truncated, self.operation.outcome())

    def resize_transport(self, width: int, height: int) -> None:
        self.operation.resize(width, height)

    async def close_transport(self) -> None:
        # Active acquisition already revokes another start. Only a never-started
        # operation needs retirement; retain the SAME active task while joining.
        self.operation = self.operation.retire()
        await self.operation.close()

    def begin_transport(self) -> asyncio.Future[Any]:
        operation = self.operation.start(self)
        self.operation = operation
        return operation.ready

    async def wait(self) -> TerminalCompletion:
        return await self.operation.wait()

    async def run(self, ready: asyncio.Future[PtyProcess]):
        try:
            async with AsyncExitStack() as cleanup:
                command = self.command
                acquired = await PtyProcess.acquire(
                    command.shell_command,
                    env=command.environment(),
                    cwd=command.cwd,
                    width=self.state.width,
                    height=self.state.height,
                    cleanup=cleanup,
                )
                ready.set_result(acquired)
                while True:
                    data = await shell_read(acquired.reader, 128 * 1024)
                    self._record_output(data)  # Preserve partial UTF-8 bytes too.
                    self.project(await self.state.write_bytes(data, final=not data))
                    if not data:
                        break
                return TerminalCompletion.capture(await acquired.child.wait())
        except BaseException as error:
            if not ready.done():
                ready.set_exception(error)
            raise
        finally:
            self.state.show_cursor = False
            # The task's result becomes authoritative only after this returns.
            asyncio.get_running_loop().call_soon(self.project, ansi.WholeTerminal())

    async def write_stdin(self, text: str | bytes, hide_echo: bool = False):
        data = text.encode("utf-8", "ignore") if isinstance(text, str) else text
        return await self.operation.write(data)
