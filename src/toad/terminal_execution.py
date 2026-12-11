"""Owns the original PTY and its outcomes; mounted views only display them."""

from __future__ import annotations

import asyncio
import codecs
import os
import pty
import shlex
import signal
import termios
from abc import abstractmethod
from collections import deque
from contextlib import AsyncExitStack, suppress
from dataclasses import dataclass, field
from io import FileIO
from collections.abc import Mapping

from acp import schema as protocol
from agent_comms.execution.child_outcome import (
    ChildOutcome,
    ExitedOutcome,
    SignaledOutcome,
)
from agent_comms.execution.child_process import (
    AttachedChild,
    TerminalChildStdio,
    join_retirement,
)
from live_surfaces.subscriptions import SurfaceSubscriptions
from metaclass_registry.declared_family import DeclaredFamily
from metaclass_registry.mro_dispatch import MroDispatch, handles

from live_surfaces.terminal import ansi
from toad.shell_read import shell_read
from toad.terminal_environment import TerminalEnvironment


@dataclass
class Command:
    """A command and corresponding environment."""

    script: str
    """One compiled shell invocation; never reclassified from its text."""
    env: Mapping[str, str]
    """Environment variables."""
    cwd: str | None
    """Current working directory."""
    shell: str = field(default_factory=lambda: TerminalEnvironment.login_shell(os.environ), kw_only=True)
    """Original launch shell; catalog scripts explicitly select /bin/sh."""

    @classmethod
    def for_script(cls, script: str, *, env: Mapping[str, str] | None = None, cwd: str | None = None) -> Command:
        """Catalog shell scripts use the standard shell and terminal environment."""
        return cls(script, TerminalEnvironment.for_child(os.environ) | (env or {}), cwd, shell="/bin/sh")

    @classmethod
    def for_argv(cls, command: str, args: list[str], *, env: Mapping[str, str], cwd: str) -> Command:
        """Compile ACP executable/arguments exactly once at its typed boundary."""
        return cls(shlex.join([command, *args]), env, cwd)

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


@dataclass(frozen=True)
class PtyProcess:
    """Complete acquired handles, scoped by the execution's AsyncExitStack."""

    child: AttachedChild
    master: FileIO
    reader: asyncio.StreamReader
    transport: asyncio.ReadTransport

    @classmethod
    async def acquire(
        cls,
        command: tuple[str, ...],
        *,
        env: Mapping[str, str],
        cwd,
        width: int,
        height: int,
        cleanup: AsyncExitStack,
        buffer_size: int = 128 * 1024,
    ):
        master, slave = pty.openpty()
        master_file = cleanup.enter_context(os.fdopen(master, "rb", 0))
        slave_file = cleanup.enter_context(os.fdopen(slave, "wb", 0))
        os.set_blocking(master, False)
        # The child can query its geometry immediately after exec.
        cls.resize_fd(master, width, height)

        reader = asyncio.StreamReader(buffer_size)
        protocol = asyncio.StreamReaderProtocol(reader)
        transport, _ = await asyncio.get_running_loop().connect_read_pipe(
            lambda: protocol,
            master_file,
        )
        cleanup.callback(transport.close)

        async def acquire_child():
            child = await AttachedChild.start(
                command,
                stdio=TerminalChildStdio(slave_file),
                env=env,
                cwd=cwd,
            )
            cleanup.push_async_callback(child.stop)
            return child

        spawn = asyncio.create_task(acquire_child())
        try:
            child = await asyncio.shield(spawn)
        except asyncio.CancelledError:
            # Register the SAME child before releasing its descriptors, even
            # when cancellation races the operating system's actual spawn.
            await join_retirement(spawn)
            raise
        slave_file.close()
        return cls(child, master_file, reader, transport)

    def resize(self, width: int, height: int):
        with suppress(OSError, ValueError):
            self.resize_fd(self.master.fileno(), width, height)

    @staticmethod
    def resize_fd(fd: int, width: int, height: int):
        termios.tcsetwinsize(fd, (height, width))

    async def write(self, data: bytes) -> int:
        # Nonblocking owned FD is consumed on this loop, not by a delayed
        # thread that could write to an unrelated reused descriptor.
        try:
            return os.write(self.master.fileno(), data)
        except OSError, ValueError:
            return 0

    def kill(self) -> None:
        self.child.force()

    async def close(self):
        """Hang up the terminal: the launched child stops, then the master closes.

        A process the child left behind (an interactive shell, a background job)
        can hold the slave open forever; the master's EOF must not wait for it.
        """
        await self.child.stop()
        self.transport.close()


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


class TerminalExecution(SurfaceSubscriptions):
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
        self._output_byte_limit = output_byte_limit
        self._output: deque[bytes] = deque()
        self._bytes_read = 0
        self._output_bytes_count = 0
        self.operation: TerminalOperation = NewTerminalOperation()
        # An existing ANSI resource retains prefixes and sequential command output.
        self.state = ansi.TerminalState(self.write_stdin, width=width, height=height) if state is None else state

    @property
    def command(self):
        return self._command

    @property
    def tool_state(self):
        output, truncated = self.get_output()
        return ToolState(output, truncated, self.operation.outcome())

    def attach(self, terminal):
        terminal.set_state(self.state)
        terminal.set_write_to_stdin(self.write_stdin)
        self.subscribe(terminal)
        terminal.present_execution(ansi.WholeTerminal())

    def detach(self, terminal=None):
        if terminal is None:
            self.close_subscriptions()
        else:
            self.unsubscribe(terminal)

    def project(self, damage: ansi.TerminalDamage):
        for terminal in self.subscribers:
            if terminal.is_attached:
                terminal.present_execution(damage)

    def update_size(self, width: int, height: int):
        self.state.update_size(width, height)
        self.operation.resize(width, height)
        self.project(ansi.WholeTerminal())

    async def close(self):
        self.detach()
        # Active acquisition already revokes another start. Only a never-started
        # operation needs retirement; retain the SAME active task while joining.
        self.operation = self.operation.retire()
        await self.operation.close()

    async def start(self):
        operation = self.operation.start(self)
        self.operation = operation
        self.state.bind_stdin(self.write_stdin)
        self.state.show_cursor = True
        await asyncio.shield(operation.ready)

    async def run(self, ready: asyncio.Future[PtyProcess]):
        try:
            async with AsyncExitStack() as cleanup:
                command = self.command
                acquired = await PtyProcess.acquire(
                    command.shell_command,
                    env=os.environ | command.env,
                    cwd=command.cwd,
                    width=self.state.width,
                    height=self.state.height,
                    cleanup=cleanup,
                )
                ready.set_result(acquired)
                decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
                while True:
                    data = await shell_read(acquired.reader, 128 * 1024)
                    self._record_output(data)  # Preserve partial UTF-8 bytes too.
                    if decoded := decoder.decode(data, final=not data):
                        self.project(await self.state.write(decoded))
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

    def _record_output(self, data: bytes) -> None:
        """Keep a record of the bytes left.

        Store at most the limit set in self._output_byte_limit (if set).

        """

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
        """Get the output.

        Returns:
            A tuple of the output and a bool to indicate if the output was truncated.
        """
        output_bytes = b"".join(self._output)

        def is_continuation(byte_value: int) -> bool:
            """Check if the given byte is a utf-8 continuation byte.

            Args:
                byte_value: Ordinal of the byte.

            Returns:
                `True` if the byte is a continuation, or `False` if it is the start of a character.
            """
            return (byte_value & 0b11000000) == 0b10000000

        truncated = self._bytes_read > len(output_bytes)
        if self._output_byte_limit is not None and len(output_bytes) > self._output_byte_limit:
            truncated = True
            output_bytes = output_bytes[len(output_bytes) - self._output_byte_limit :]
            # Must start on a utf-8 boundary
            # Discard initial bytes that aren't a utf-8 continuation byte.
            for offset, byte_value in enumerate(output_bytes):
                if not is_continuation(byte_value):
                    if offset:
                        output_bytes = output_bytes[offset:]
                    break
            else:
                output_bytes = b""  # No complete leading code point fits the bound.

        output = output_bytes.decode("utf-8", "replace")
        return output, truncated
