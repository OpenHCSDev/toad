"""A source's pages read and prepared for drawing, bounded by the reader's demand: the
sources every frontend reads, the ranges a view draws, and the work that prepares a page off
the UI thread. Nothing here draws or imports a toolkit."""

import asyncio
from abc import abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import ClassVar

from agent_comms.execution.transcript_sources import TranscriptCursor
from agent_comms.messaging.historical_wire import ConversationObservation, UnobservedConversation
from agent_comms.messaging.message_page import MessagePage
from agent_comms.transcript.transcript_wire import TranscriptPage

from toad.client.commands import NoTargetContext
from toad.client.connection import CoordinationAccess, Observation
from toad.client.fragments import HistoryFragment
from toad.client.history_preparation import OLDER_END, PageEnd, PageRequest
from toad.client.history_reads import NothingToRead, PaintedRead
from toad.client.history_state import DEFERRED_WORK, SourceWork
from toad.client.input_decision import TranscriptNotReady
from toad.client.prepared_page import (
    DrawnPage,
    HeldProjection,
    NoProjection,
    PreparedTranscriptPage,
)
from toad.client.resource_release import ResourceRelease
from toad.client.submission import ComposeAccess, SubmissionOwner, SubmissionStart, SubmittedText
from toad.commit_claims import RETAINED_SOURCE_CLAIM, CommitClaim, RetainedBlockClaim
from toad.core.events import CoordinationObserved
from toad.status_thread import NoStatusThread
from toad.work_preparation import (
    PreparationRuntime,
    PreparationScope,
    PreparationStorage,
    PreparationWork,
    PreparedResult,
    PreparedValue,
    RetainedBytesStorage,
    ReusableWork,
    ShallowCopiedValue,
    WorkKey,
    WorkLane,
)


class PreparedPageSource:
    """One lifetime-owned source of prepared pages, independent of widget paging."""

    runtime: PreparationRuntime
    scope: PreparationScope
    through: TranscriptCursor

    def __init__(self) -> None:
        # This source holds the resources after their widgets detach. These are the
        # original accepted resources, not another cache of transport pages.
        self.held_pages: tuple[PreparedTranscriptPage, ...] = ()
        self.projection_source: HeldProjection = NoProjection()

    @property
    def retained_source_bytes(self) -> int:
        return sum(page.retained_bytes for page in self.held_pages) + self.projection_source.retained_source_bytes

    def measure_held(self, pages: tuple[PreparedTranscriptPage, ...],
                     projection: HeldProjection = NoProjection()) -> None:
        """Reader ranges reference these same fragments; charge them once."""
        for page in pages:
            page.measure_sources()
        projection.measure_projection()

    def observe_availability(
        self, view, access: CoordinationAccess, resume: Callable[[object], object]
    ) -> ResourceRelease:
        """How a paused read learns its source can answer again: watch both the view's thread
        scope (a no-op on wire conversations whose scope is `NoTranscript`) and Core's
        coordination stream so reconnection resumes paused transcript and wire reads alike."""
        release = ResourceRelease()
        release.enter_context(view.thread_scope.observe(view, access, resume))
        release.callback(
            view.retire_core,
            view.observe_core_callback(access.events, CoordinationObserved, resume),
        )
        return release

    def park(self, pages: tuple[PreparedTranscriptPage, ...],
             projection: HeldProjection = NoProjection()) -> None:
        if self.closed:
            raise ValueError("Cannot retain a revoked transcript source")
        self.held_pages, self.projection_source = pages, projection

    def release_held(self) -> None:
        """Native acquisition takes these same resources, not materialized copies."""
        self.held_pages, self.projection_source = (), NoProjection()

    async def for_rebuild(self) -> PreparedPageSource:
        """An ordinary parked source keeps its original pages."""
        return self

    @property
    def closed(self) -> bool:
        return self.scope.closed

    async def get(self, request: PageRequest) -> PreparedTranscriptPage:
        if self.closed:
            raise asyncio.CancelledError
        prepared = await self._get(request)
        if self.closed:
            raise asyncio.CancelledError
        return prepared

    async def accept_page(
        self, history, edge: DrawnPage, prepared: PreparedTranscriptPage,
    ) -> bool:
        """Immutable saved reads already carry their validated source cut."""
        return True

    @abstractmethod
    async def _get(self, request: PageRequest) -> PreparedTranscriptPage: ...

    async def prepare(self, request: PageRequest) -> None:
        if not self.closed:
            await self._prepare(request)

    @abstractmethod
    async def _prepare(self, request: PageRequest) -> None: ...

    @property
    def commit_claim(self) -> CommitClaim:
        return RETAINED_SOURCE_CLAIM

    def contains(self, cursor: TranscriptCursor) -> bool:
        return self.through.contains(cursor)

    def accepts_commit(self, cursor: TranscriptCursor) -> bool:
        return cursor.contains(self.through)

    def has_more(self, end: PageEnd, page: TranscriptPage) -> bool:
        return end.has_more(self.through, page)

    def has_older(self, page: TranscriptPage) -> bool:
        return page.has_older

    def edge_reached(self, request: PageRequest, boundary) -> bool:
        return request.cursor == boundary

    async def latest(self, prepared: PreparedTranscriptPage) -> PreparedTranscriptPage:
        if prepared.page.after.same_position(self.through):
            return prepared.for_view()
        return (await self.get(PageRequest(OLDER_END, self.through))).for_view()

    @abstractmethod
    def prefix(self, through: TranscriptCursor) -> PreparedPageSource: ...

    async def prepare_next(self, page: TranscriptPage, end: PageEnd) -> None:
        if self.has_more(end, page):
            await self.prepare(end.adjacent(page))

    async def prepare_next_page(self, page: TranscriptPage, end: PageEnd) -> PreparedTranscriptPage | None:
        """Warm and return the adjacent prepared page so read-ahead can pre-render its edge
        fragments and chain the next transport page ahead during fast scrolling."""
        if self.has_more(end, page):
            return await self.get(end.adjacent(page))
        return None

    def _close_reader(self) -> None:
        self.runtime.discard_scope(self.scope)

    def _release_ranges(self) -> None:
        self.projection_source.close()
        self.release_held()

    def close(self) -> None:
        self._close_reader()
        self._release_ranges()


@dataclass(frozen=True)
class SourcePageWork[Cursor = TranscriptCursor](PreparationStorage[PreparedTranscriptPage], PreparationWork[PreparedTranscriptPage]):
    """Read and prepare one page of a source off the UI thread; each kind of source owns how."""

    scope: PreparationScope
    loader: Callable[..., Awaitable[TranscriptPage]]
    through: Cursor
    request: PageRequest[Cursor]
    lane = WorkLane.MODEL

    @property
    def work_key(self) -> WorkKey:
        # An older page is immutable as its source grows; a newer read ends at the source end.
        return WorkKey(type(self), self.request.end.work_revision(self.request, self.through), self.scope)

    async def identity(self, runtime: PreparationRuntime) -> WorkKey:
        return self.work_key

    @abstractmethod
    async def execute(self, runtime: PreparationRuntime, key: WorkKey) -> PreparedResult[PreparedTranscriptPage]: ...


@dataclass(frozen=True)
class RetainedPageWork[Cursor = TranscriptCursor](
    RetainedBytesStorage[PreparedTranscriptPage],
    ReusableWork[PreparedTranscriptPage],
    SourcePageWork[Cursor],
):
    """A page read retained in PreparationRuntime and delivered by shallow copy."""

    def store_result(self, result: PreparedTranscriptPage) -> PreparedValue[PreparedTranscriptPage]:
        return ShallowCopiedValue(result, self.result_size(result))


class ReplaceablePageSource(PreparedPageSource):
    """A complete source can prepare another reading without closing this one."""

    @abstractmethod
    def replacement(self, through) -> ReplaceablePageSource: ...

    @abstractmethod
    async def route_is_current(self) -> bool:
        """Whether the route still selects this source. ``WirePageBuffer`` checks the
        live wire; ``ClosedHistory`` always returns False; ``SavedHistory`` is always
        True (a saved snapshot IS what you asked for). Declared abstract here so any
        new ``ReplaceablePageSource`` subclass has to answer; the caller
        ``HistoryReads.source_is_current`` depends on every source satisfying it."""

    def route_replaced(self) -> bool:
        """Whether the active connection has moved to a different bus than this source's.
        False during temporary disconnects so open views keep their messages visible."""
        return False

    def reads_from(self, root: str | Path) -> bool:
        """Whether this reader reads a conversation from ``root``; a closed one reads none."""
        return False

    def style_differs(self, style) -> bool:
        """Whether the messages are drawn in a style other than ``style``: a source that
        draws no bus messages (a closed or saved transcript) has none to restyle."""
        return False

    async def restyle_to(self, history, style) -> None:
        """Draw the bus messages in ``style``; a source drawing none has nothing to do."""


class SavedHistory(ReplaceablePageSource):
    """Prepared pages for a snapshot; storage and work limits belong to the runtime.

    The loader retains ownership of transcript/routing semantics and off-loop
    I/O. CPU preparation uses the application's existing renderer. Foreground
    consumers share in-flight requests; cancelling one waiter cannot release a
    still-running read's slot or publish it into a closed view.

    `fragments` carries the frontend's fragment-flavor choice (Textual's draw-path
    subclasses or Qt's row-paint subclasses) through to the render task without
    forwarders restating it.
    """

    # The work that reads and prepares one page of this kind of source.
    work: ClassVar[type[SourcePageWork]]

    def __init__(
        self, loader: Callable[..., Awaitable[TranscriptPage]], through: TranscriptCursor,
        runtime: PreparationRuntime, *, fragments,
    ) -> None:
        super().__init__()
        self.loader, self.through, self.runtime = loader, through, runtime
        self.fragments = fragments
        self.scope = PreparationScope()

    def prefix(self, through) -> PreparedPageSource:
        return SavedPrefix(self, self.loader, through, self.runtime, fragments=self.fragments)

    def replacement(self, through) -> SavedHistory:
        return type(self)(self.loader, through, self.runtime, fragments=self.fragments)

    async def route_is_current(self) -> bool:
        """A saved snapshot IS the route — the file doesn't move under us."""
        return True

    def read_task(self, request: PageRequest) -> SourcePageWork:
        return self.work(self.scope, self.loader, self.through, request, self.fragments)

    async def _get(self, request: PageRequest) -> PreparedTranscriptPage:
        result = await self.runtime.submit(self.read_task(request))
        return result.for_view()

    async def _prepare(self, request: PageRequest) -> None:
        await self.runtime.prepare(self.read_task(request))


class SavedPrefix(SavedHistory):
    def __init__(self, earlier: SavedHistory, loader: Callable[..., Awaitable[TranscriptPage]], through, runtime: PreparationRuntime, *, fragments) -> None:
        super().__init__(loader, through, runtime, fragments=fragments)
        self.earlier = earlier

    def replacement(self, through) -> SavedHistory:
        # A replacement reads the complete source; it must not delegate older
        # reads to the superseded prefix's preparation scope.
        return self.earlier.replacement(through)

    def read_task(self, request: PageRequest):
        # Keep the upstream task's declared native/wire behavior, bounded here.
        return replace(self.earlier.read_task(request), scope=self.scope, through=self.through)

    async def _get(self, request: PageRequest):
        return await request.end.edge((self.earlier.get, super()._get))(request)

    async def _prepare(self, request: PageRequest) -> None:
        await request.end.edge((self.earlier.prepare, super()._prepare))(request)


class RetainedPageSource(ReplaceablePageSource):
    """A local entry closed this source range; later commits cannot replace it."""

    @property
    def commit_claim(self) -> CommitClaim:
        return RetainedBlockClaim()


class FrozenSavedPrefix(RetainedPageSource, SavedPrefix):
    """The ordinary saved pager, bounded where a local entry arrived."""

    def close(self) -> None:
        super().close()
        self.earlier.close()


class SourceObservation:
    async def apply(self, history, source: ReplaceablePageSource) -> bool:
        await history.publish_held_latest()
        return not history.undrawn


class Unchanged(SourceObservation):
    async def apply(self, history, source: ReplaceablePageSource) -> bool:
        if not history.undrawn:
            return (history.pages[-1].prepared.page.after != source.through
                    and await history.extend(source.through))
        return await super().apply(history, source)


class ClosedHistory(ReplaceablePageSource):
    """A retained range without a saved reader; its pages remain usable."""

    revision = UnobservedConversation()

    def __init__(self, through: TranscriptCursor, runtime: PreparationRuntime) -> None:
        super().__init__()
        self.through, self.runtime = through, runtime
        self.scope = PreparationScope()

    def uses_observation(self, observation: Observation) -> bool:
        return False

    async def route_is_current(self) -> bool:
        return False

    def status_thread(self, access: CoordinationAccess):
        return NoStatusThread()

    def command_context(self, view) -> NoTargetContext:
        return NoTargetContext()

    def refresh_identity(self, view) -> None:
        """A closed history reads no root; a retired view has no references to follow."""

    def begin_submission(
        self, view, owner: SubmissionOwner, submission: SubmittedText
    ) -> SubmissionStart:
        return owner.unbound(submission, TranscriptNotReady())

    def schedule_refresh(self, view) -> SourceWork:
        return DEFERRED_WORK

    def painted_read(self, history) -> PaintedRead:
        return NothingToRead()

    async def change_style(self, history) -> None:
        return

    async def read_revision(self):
        raise ValueError("This transcript has no saved-source reader")

    async def observe_changes(self, revision: ConversationObservation):
        return Unchanged()

    def seen_page(self, history, seen: tuple[HistoryFragment, ...]):
        return None

    async def mark_page(self, page: MessagePage) -> None:
        raise ValueError("This transcript has no saved-source reader")

    async def compose_access(self) -> ComposeAccess:
        """A source not yet ready holds compose, and takes nothing."""
        return ComposeAccess(read_only=True, takes_files=False)

    async def update_mentions(self, view) -> None:
        return

    async def status_text(self, *, read_only: bool) -> str:
        return "Conversation source is not ready"

    def has_more(self, end: PageEnd, page) -> bool:
        return False

    def has_older(self, page) -> bool:
        return False

    def edge_reached(self, request: PageRequest, boundary) -> bool:
        return True

    async def latest(self, prepared: PreparedTranscriptPage):
        return prepared.for_view()

    def prefix(self, through):
        return ClosedHistory(through, self.runtime)

    def replacement(self, through) -> ClosedHistory:
        return ClosedHistory(through, self.runtime)

    async def _get(self, request: PageRequest):
        raise ValueError("This transcript has no saved-source reader")

    async def _prepare(self, request: PageRequest) -> None:
        # No saved read can be speculated for a retained-only range.
        return


class FrozenClosedHistory(RetainedPageSource, ClosedHistory):
    """A local entry before any saved source retains only the empty prefix."""
