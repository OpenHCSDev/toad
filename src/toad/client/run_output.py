"""Borrowed execution readers share Core delivery, never a process or a GUI byte queue."""

from abc import ABC, abstractmethod
from collections.abc import Iterator
from functools import cached_property
from itertools import count
from weakref import WeakValueDictionary

from agent_comms.storage.file_append import FileAppendCursor, FileAppendStart, FileCutLost
from agent_comms.transport.background_runs import BackgroundRun
from agent_comms.ui_model.observation import ObservationRequest
from agent_comms.ui_model.surface_observation import (
    ObserveRunOutputs,
    RunOutputInterest,
    RunOutputObserved,
    RunOutputUnreadable,
    StopRunOutputs,
)
from live_surfaces.projection import SurfaceRepaint
from live_surfaces.terminal.ansi import TerminalState
from metaclass_registry.mro_dispatch import MroDispatch, handles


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


class RunOutputSubscriptions(MroDispatch):
    """Execution interests belong to the same connection as every other UI observation."""

    @cached_property
    def run_output_readers(self) -> WeakValueDictionary[RunOutputInterest, TerminalOutputReader]:
        return WeakValueDictionary()

    @cached_property
    def run_output_ids(self) -> Iterator[int]:
        """Reader identities survive reconnection; RPC identities do not."""
        return count()

    @abstractmethod
    def run_output_peer(self) -> RunOutputPeer: ...

    def follow_run_output(self, reader: TerminalOutputReader, run: BackgroundRun) -> None:
        reader.output_interest = RunOutputInterest(next(self.run_output_ids), run)
        self.run_output_readers[reader.output_interest] = reader
        self.update_run_output_interest()

    def leave_run_output(self, reader: TerminalOutputReader) -> None:
        # A source failure can release the interest before its document is evicted.
        self.run_output_readers.pop(reader.output_interest, None)
        self.update_run_output_interest()

    def update_run_output_interest(self) -> None:
        interests = frozenset(self.run_output_readers)
        self.run_output_peer().tell(ObserveRunOutputs(interests) if interests else StopRunOutputs())

    @handles(RunOutputObserved)
    async def run_output_observed(self, result: RunOutputObserved, observed: RunOutputPeer) -> None:
        reader = self.run_output_readers.get(result.interest)
        if reader is not None:
            try:
                await reader.output_observed(result)
            except FileCutLost as error:
                self.leave_run_output(reader)
                reader.output_unreadable(error)

    @handles(RunOutputUnreadable)
    async def run_output_unreadable(self, result: RunOutputUnreadable, observed: RunOutputPeer) -> None:
        reader = self.run_output_readers.get(result.interest)
        if reader is not None:
            self.leave_run_output(reader)
            reader.output_unreadable(result.error)
