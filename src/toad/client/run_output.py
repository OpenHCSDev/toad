"""Borrowed execution readers share Core delivery, never a process or a GUI byte queue."""

from abc import ABC, abstractmethod
from functools import cached_property
from agent_comms.storage.file_append import FileAppendCursor, FileAppendStart, FileCutLost
from agent_comms.ui_model.observation import ObservationRequest
from agent_comms.ui_model.surface_observation import (
    RunOutputInterest,
    RunOutputObserved,
)
from live_surfaces.projection import SurfaceRepaint
from live_surfaces.terminal.ansi import TerminalState


class RunOutputPeer(ABC):
    """The existing observation owns request delivery."""

    @abstractmethod
    def tell(self, wanted: ObservationRequest) -> None: ...


class TerminalOutputReader(SurfaceRepaint):
    """One view's parser and cut; reconnect replay never duplicates retained history."""

    surface: TerminalState
    output_interest: RunOutputInterest

    @cached_property
    def output_cursor(self) -> FileAppendCursor:
        return FileAppendStart()

    async def output_observed(self, result: RunOutputObserved) -> None:
        chunk = result.chunk
        consumed = self.output_cursor.offset_in(chunk.revision)
        if chunk.offset > consumed:
            raise FileCutLost(f"Terminal output skipped bytes {consumed}:{chunk.offset}")
        if chunk.stop < consumed:
            return  # A new observation is replaying this reader's already retained prefix.
        damage = await self.surface.write_bytes(
            chunk.content[consumed - chunk.offset:], final=result.final,
        )
        self.output_cursor = chunk
        self.surface.repaint(damage, self)

    @abstractmethod
    def output_unreadable(self, error: Exception) -> None:
        """Show a lost source at this reader, without retiring other readers."""

