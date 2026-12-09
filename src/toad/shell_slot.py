"""Whether a view holds a shell process, and what each case does with it."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass

from toad.core.link_context_changed import CoreEventStream
from toad.shell import Shell
from toad.surface_binding import SurfaceBinding

type ShellSurface = Callable[[CoreEventStream], SurfaceBinding]


class ShellSlot(ABC):
    """A view's shell: none started yet, or one it holds."""

    @abstractmethod
    def running(self, start: Callable[[], Shell]) -> HeldShell:
        """The slot holding a live shell, starting one when there is none."""

    @property
    @abstractmethod
    def directory_pending(self) -> bool:
        """The shell was asked to change directory and has not reported arriving."""

    @abstractmethod
    async def change_directory(self, path: str) -> None: ...

    @abstractmethod
    async def attach(self, surface: ShellSurface) -> None: ...

    @abstractmethod
    async def detach(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...


class NoShell(ShellSlot):
    """No shell process exists; the first command starts one in the view's directory."""

    def running(self, start: Callable[[], Shell]) -> HeldShell:
        return HeldShell(start())

    @property
    def directory_pending(self) -> bool:
        return False

    async def change_directory(self, path: str) -> None:
        """The next shell starts in the view's working directory."""

    async def attach(self, surface: ShellSurface) -> None:
        """Nothing is running to show."""

    async def detach(self) -> None:
        """Nothing is running to hide."""

    async def close(self) -> None:
        """No process to end."""


@dataclass(frozen=True)
class HeldShell(ShellSlot):
    shell: Shell

    def running(self, start: Callable[[], Shell]) -> HeldShell:
        return HeldShell(start()) if self.shell.is_finished else self

    @property
    def directory_pending(self) -> bool:
        return bool(self.shell.pending_directory)

    async def change_directory(self, path: str) -> None:
        if not self.shell.is_finished:
            async with asyncio.timeout(2):
                await self.shell.change_directory(path)

    async def attach(self, surface: ShellSurface) -> None:
        await self.shell.attach(surface(self.shell.events))

    async def detach(self) -> None:
        await self.shell.detach()

    async def close(self) -> None:
        await self.shell.close()
