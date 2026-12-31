from __future__ import annotations

import asyncio
import codecs
import os
from contextlib import AsyncExitStack
import logging
from agent_comms.execution.child_process import ControllingTerminalCommand
from agent_comms.execution.shell_command import Command
from agent_comms.execution.terminal_environment import login_shell
from toad.terminal_execution import ResizableTerminal, SurfaceAttacher
from toad.core.link_context_changed import CoreEventStream
from toad.surface_binding import DetachedSurfaceBinding, SurfaceBinding
from toad.core.source_events import CurrentWorkingDirectoryChanged

from toad.shell_read import shell_read
from live_surfaces.terminal import ansi
from toad.shell_output import ShellCommandOutput, ShellOutput, ShellTerminalOutput
from toad.terminal_execution import (
    NewTerminalOperation,
    PtyProcess,
    TerminalCompletion,
    TerminalOperation,
)


class Shell(ResizableTerminal, SurfaceAttacher):
    """Own one retained shell process and its original terminal output."""

    def __init__(
        self,
        working_directory: str,
        *,
        terminal_size: tuple[int, int],
        shell="",
        start="",
        hide_start: bool = True,
    ) -> None:
        self.events = CoreEventStream(self)
        self.surface: SurfaceBinding = DetachedSurfaceBinding()
        self.outputs: list[ShellOutput] = []
        self.output: ShellTerminalOutput | None = None
        self._presentation_lock = asyncio.Lock()
        self._terminal_size = terminal_size
        self.operation: TerminalOperation = NewTerminalOperation()
        self.working_directory = working_directory

        self.new_log: bool = False
        self.shell = shell
        self.shell_start = start
        self.hide_start = hide_start

        self._hide_echo: set[bytes] = set()
        """A set of byte strings to remove from output."""

        self._hide_output = hide_start
        self._pending_directory: str | None = None
        """Hide all output."""

    @property
    def is_finished(self) -> bool:
        return self.operation.outcome().finished

    async def wait_for_ready(self) -> None:
        await self.operation.process()

    def focus_output(self) -> None:
        if self.output is not None:
            self.output.focus()

    async def attach(self, binding: SurfaceBinding) -> None:
        async with self._presentation_lock:
            self.surface.close()
            for output in self.outputs:
                output.detach()
            self.surface = binding
            binding.prepare_shell(self)
            for output in self.outputs:
                await binding.present_shell(output)

    async def detach(self) -> None:
        async with self._presentation_lock:
            self.surface.close()
            self.surface = DetachedSurfaceBinding()
            for output in self.outputs:
                output.detach()

    async def _present(self, output: ShellOutput) -> None:
        async with self._presentation_lock:
            await self.surface.present_shell(output)

    async def close(self) -> None:
        """Closing a logical session ends its owned PTY; UI retirement does not."""
        await self.detach()
        self.operation = self.operation.retire()
        await self.operation.close()
        self.outputs.clear()
        self.output = None

    async def run(self, ready):
        try:
            return await self._run_pty(ready)
        except BaseException as error:
            if not ready.done():
                ready.set_exception(error)
            if isinstance(error, Exception):
                self.surface.shell_failed(error)
            raise

    @property
    def pending_directory(self) -> str | None:
        return self._pending_directory

    async def is_busy(self) -> bool:
        """Observe the children of this SAME acquired shell incarnation."""
        process = await self.operation.process()
        try:
            import psutil
        except ImportError:
            return False

        def children():
            if not process.child.alive():
                return False
            try:
                return bool(psutil.Process(process.child.pid).children(recursive=True))
            except psutil.NoSuchProcess, psutil.AccessDenied:
                return False

        return await asyncio.to_thread(children)

    async def send(self, command: str, width: int, height: int) -> None:
        await self.wait_for_ready()
        self._terminal_size = width, height

        if self.output is not None:
            self.output.finalize()
            self.output = None
        command_output = ShellCommandOutput(command)
        self.outputs.append(command_output)
        await self._present(command_output)

        self.operation.resize(width, max(height, 1))

        if self._pending_directory is not None:
            import shlex

            command = (
                f"cd -- {shlex.quote(self._pending_directory)} && {{\n{command}\n}}"
            )
        get_pwd_command = f"{command};" + r'printf "\e]2025;$(pwd);\e\\"' + "\n"
        await self.write(get_pwd_command, hide_echo=True)

    async def change_directory(self, path: str) -> None:
        """Move an idle shell now, or apply the change before its next command."""
        import shlex

        self.working_directory = path
        self._pending_directory = path
        await self.wait_for_ready()
        if not await self.is_busy():
            await self.write(
                f"cd -- {shlex.quote(path)};" + r'printf "\e]2025;$(pwd);\e\\"' + "\n",
                hide_echo=True,
                hide_output=True,
            )

    async def send_input(self, text: str, paste: bool = False) -> None:
        await self.wait_for_ready()
        if paste and self.output is not None and self.output.state.bracketed_paste:
            text = f"\x1b[200~{text}\x1b[201~"
        await self.write(f"{text}\n", hide_echo=True)

    def start(self, binding: SurfaceBinding) -> None:
        self.surface = binding
        binding.prepare_shell(self)
        self.operation = self.operation.start(self)
        logging.getLogger(__name__).debug("shell starting")

    async def interrupt(self) -> None:
        """Interrupt the running command."""
        await self.write(b"\x03")

    def update_size(self, width: int, height: int) -> None:
        """Update the size of the shell pty.

        Args:
            width: Desired width.
            height: Desired height.
        """
        self._terminal_size = width, height
        if self.output is not None:
            self.output.state.update_size(width, height)
        self.operation.resize(width, max(height, 1))

    async def write(
        self, text: str | bytes, hide_echo: bool = False, hide_output: bool = False
    ) -> int:
        text_bytes = text.encode("utf-8", "ignore") if isinstance(text, str) else text

        if hide_echo:
            for line in text_bytes.split(b"\n"):
                if line:
                    self._hide_echo.add(line)
        result = await self.operation.write(text_bytes)
        self._hide_output = hide_output
        return result

    async def _run_pty(self, ready):
        current_directory = self.working_directory
        # exec env: the interactive shell IS the terminal's child, so is_busy
        # sees only what the user started, not a wrapping `sh -c` left behind.
        # env keeps a configured `VAR=x shell args` meaning what it says.
        command = Command.for_script(
            f"exec env {self.shell or login_shell(os.environ)}",
            cwd=current_directory,
        )
        # Existing typed child initialization performs TTY acquisition AFTER
        # exec, in the SAME identity-bound child, never Python preexec_fn.
        launch = ControllingTerminalCommand(command.argv)
        BUFFER_SIZE = 64 * 1024
        async with AsyncExitStack() as cleanup:
            acquired = await PtyProcess.acquire(
                launch.argv(), env=command.env, cwd=command.working_directory(),
                width=self._terminal_size[0], height=max(self._terminal_size[1], 1),
                cleanup=cleanup, buffer_size=BUFFER_SIZE,
            )
            ready.set_result(acquired)
            if shell_start := self.shell_start.strip():
                shell_start = self.shell_start.strip()
                if not shell_start.endswith("\n"):
                    shell_start += "\n"
                await self.write(shell_start, hide_echo=False, hide_output=self.hide_start)

            unicode_decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

            while True:
                data = await shell_read(acquired.reader, BUFFER_SIZE)

                for string_bytes in list(self._hide_echo):
                    remove_bytes = string_bytes
                    if remove_bytes in data:
                        remove_start = data.index(remove_bytes)
                        try:
                            next_line = data.index(b"\n", remove_start + len(remove_bytes))
                        except ValueError:
                            data = data.replace(remove_bytes, b"\x1b[2K")
                        else:
                            data = data[:remove_start] + b"\x1b[2K" + data[next_line + 1 :]

                        self._hide_echo.discard(string_bytes)

                if line := unicode_decoder.decode(data, final=not data):
                    if self.output is None or self.output.finalized:
                        self.output = ShellTerminalOutput(ansi.TerminalState(
                            self.write, width=self._terminal_size[0], height=self._terminal_size[1]
                        ))
                        self.outputs.append(self.output)
                    output = self.output
                    damage = await output.state.write(line, hide_output=self._hide_output)
                    new_directory = output.state.current_directory
                    if new_directory:
                        output.finalized = True
                    await self._present(output)
                    output.project(damage)
                    if new_directory == self._pending_directory:
                        self._pending_directory = None
                    if new_directory and new_directory != current_directory:
                        current_directory = self.working_directory = new_directory
                        self.events.publish(CurrentWorkingDirectoryChanged(new_directory))
                    if output.finalized and output.state.scrollback_buffer.is_blank:
                        output.finalize()
                        self.outputs.remove(output)
                        self.output = None

                if not data:
                    break

            return TerminalCompletion.capture(await acquired.child.wait())
