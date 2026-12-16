"""An application hosts one embedded Neovim that its editors share: the engine contract and the host's lifetime, free of any toolkit (the engine itself is `toad.neovim_editing.NeovimHost`)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from functools import cached_property


class AsyncClosable(ABC):
    """A resource whose shutdown runs asynchronously."""

    @abstractmethod
    async def close(self) -> None:
        """Stop the resource cleanly during shutdown."""


class NeovimEngine(AsyncClosable):
    """The embedded Neovim an application hosts and every editor's buffer shares."""


class HostsNeovim:
    """An application that owns the one embedded Neovim its editors share."""

    @cached_property
    def neovim(self) -> NeovimEngine:
        """The application's one engine, the engine family's one member (`NeovimHost`)."""
        engine, = NeovimEngine.__subclasses__()
        return engine(self)

    def start_neovim_task(self, coro):
        """Start the long-lived Neovim engine task under this application's lifetime."""
        return self.run_worker(coro, name="Neovim", exit_on_error=True)  # type: ignore[attr-defined]

    async def close_neovim(self) -> None:
        """Stop the shared embedded Neovim child cleanly during application shutdown."""
        host = self.__dict__.get("neovim")
        if host is not None:
            await host.close()

    def forget_neovim(self) -> None:
        """A failed engine is never reused; the next editor that starts gets a new one."""
        self.__dict__.pop("neovim", None)
