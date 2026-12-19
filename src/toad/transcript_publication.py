"""Source-fenced saved transcript publication; commit policy stays declared."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, replace
from functools import partial
from typing import Literal, Self

from agent_comms.coordination.errors import (
    ReadAgain,
    ReloadRequired,
    StaleRevision,
    TranscriptChanged,
)
from agent_comms.execution.acp_extension import (
    InputStartedUpdate,
    TranscriptDraftUpdate,
    TranscriptSnapshotUpdate,
)
from agent_comms.execution.child_process import join_retirement
from agent_comms.execution.transcript_sources import (
    AtFrontier,
    DraftFold,
    LatestPage,
    PageLimit,
    PagePosition,
    Through,
    TranscriptCursor,
    UnreadTranscriptCursor,
)
from agent_comms.messaging.sent_message import (
    OutgoingMessageReference,
    PublishedSentMessage,
)
from agent_comms.registry.thread_presentation import ThreadPresentation
from agent_comms.transcript.transcript_drafts import NoDraft
from agent_comms.transcript.transcript_events import TranscriptCoverage
from agent_comms.transcript.transcript_wire import TranscriptPage, TranscriptReadIdentity
from agent_comms.ui_model.observation import (
    NotPublished,
    Published,
    TranscriptPublicationState,
)
from toad.client.transcript_render import TranscriptPageRenderTask

from formbridge.forms.declared_fields import DeclaredViews
from metaclass_registry.mro_dispatch import MroDispatch, handles

from toad.client.block_claim import block_claim
from toad.client.history_coverage import NO_COVERAGE, HistoryCoverage
from toad.client.history_preparation import NEWER_END
from toad.client.prepared_page import (
    PreparedTranscriptPage,
    UnreadTranscriptPage,
)
from toad.commit_claims import (
    CommitClaim,
    CommitEvidence,
    LiveResponsePresentation,
    NativeCommitEvidence,
)
from toad.core.events import CoordinationObserved, ThreadRowsChanged
from toad.core.link_context_changed import CoreEventStream
from toad.client.committed_history import CommittedHistoryBase, ItemCoverage
from toad.core.projection import MroProjection
from toad.core.source_events import TranscriptCoverage as CoverageEvent
from toad.history_jump import PagedReader
from toad.live_output import LiveOutput
from toad.client.resource_release import AsyncResourceRelease, ResourceRelease
from toad.client.session_scope import SessionOrigin, SessionScope
from toad.publication_work import NO_PUBLICATION_WORK, PublicationWork
from toad.transcript_scope import NoTranscript, TranscriptScope
from toad.entry_placement import ChronologicalEntry, EntryPlacement
from toad.client.message_file_links import PageFiles
from toad.client.transcript_fragments import FragmentClasses, transcript_file_readers
from toad.transcript_preparation import (
    SavedSuffix,
    TranscriptPages,
)
from toad.client.prepared_pages import (
    FrozenClosedHistory,
    FrozenSavedPrefix,
    PreparedPageSource,
    SavedHistory,
)
from toad.client.history_state import (
    TRANSIENT_SOURCE_ERRORS,
    PreparedReplacementViewportRequest,
    TranscriptState,
    WorkingTranscript,
)
from toad.client.reader_position import LatestPosition, ReaderWindow, TailPosition

from toad.client.view_binding_protocols import BoundViewHost


class DraftCoverage(MroProjection[bool]):
    """Whether a live block already draws the in-progress assistant reply."""

    @handles(object)
    def uncovered(self, widget: object) -> bool:
        return False

    @handles(LiveResponsePresentation)
    def covered(self, widget: LiveResponsePresentation) -> bool:
        return True


DRAFT_COVERAGE = DraftCoverage()


def covers_live_draft(widget: object) -> bool:
    return DRAFT_COVERAGE.project_value(widget)


def retirement_candidates(widgets: Iterable[object], evidence: CommitEvidence) -> list[object]:
    return [widget for widget in widgets if block_claim(widget).covered(widget, evidence)]


def required_sequences(widgets: Iterable[object]) -> frozenset[int]:
    return frozenset(sequence for widget in widgets for sequence in block_claim(widget).required_sequences)


@dataclass(frozen=True)
class PreparedCommit(DeclaredViews):
    history: CommittedHistoryBase
    sequences: frozenset[int]

    @classmethod
    async def capture(cls, view, history: CommittedHistoryBase, page: TranscriptPage,
                      sequences: frozenset[int]) -> Self:
        """A retained reader accepts coverage without preparing replacement paint."""
        return cls(history, sequences)

    @property
    def outgoing(self) -> frozenset[OutgoingMessageReference]:
        return self.history.outgoing_coverage

    @classmethod
    def catches_up_at_latest(cls, snapshot: object) -> bool:
        """Only an append commit over a multi-page gap jumps straight to the latest window."""
        return False

    async def draw(self, cursor: TranscriptCursor, is_current: Callable[[], bool],
                   live_blocks: tuple[object, ...]) -> bool:
        """A retained viewport changes source access without drawing rows."""
        return True


@dataclass(frozen=True)
class PreparedPageCommit(PreparedCommit, shows=(PreparedPageSource,)):
    """Publish the acquired destination page through the live-block handoff."""

    history: CommittedHistoryBase
    page: PreparedTranscriptPage

    @classmethod
    async def read_snapshot[Snapshot](
        cls, read: Callable[..., Awaitable[Snapshot]], history: CommittedHistoryBase,
    ) -> Snapshot:
        """Replacement needs the complete destination, even for a closed prefix."""
        return await read()

    @classmethod
    async def capture(cls, view, history: CommittedHistoryBase, page: TranscriptPage, sequences: frozenset[int]) -> Self:
        classes = history.fragment_classes
        files = await view.transcript.page_files(page, classes)
        prepared = await TranscriptPageRenderTask(page, classes, files).prepared(view.app.preparation)
        return cls(history, sequences, prepared)

    @property
    def outgoing(self) -> frozenset[OutgoingMessageReference]:
        return self.history.outgoing_coverage | self.page.outgoing_coverage

    async def draw(self, cursor, is_current: Callable[[], bool], live_blocks) -> bool:
        history = self.history
        async with history.window.history_lock:
            if not history.source_ready or not is_current():
                return False
            operation = history.reserve_source_work(partial(CommitTranscript, live_blocks=live_blocks,
                                                                   claims=tuple(map(block_claim, live_blocks))))
        return await operation.execute(history, partial(self.publish, cursor, is_current))

    async def publish(self, cursor: TranscriptCursor, is_current: Callable[[], bool]) -> bool:
        history = self.history
        return await history.show_newest(
            PreparedReplacementViewportRequest(LatestPosition.hold(history.window), self.page),
            publication_current=is_current,
        )


class PreparedAppendCommit(PreparedPageCommit, shows=(SavedHistory,)):
    """The saved source extends its original pages, retaining their rendered prefix."""

    @classmethod
    async def read_snapshot[Snapshot](
        cls, read: Callable[..., Awaitable[Snapshot]], history: CommittedHistoryBase,
    ) -> Snapshot:
        return await read(position=history.page_source.through.later_page())

    @classmethod
    def catches_up_at_latest(cls, snapshot: object) -> bool:
        return SNAPSHOT_HAS_NEWER.project_value(snapshot)

    async def publish(self, cursor: TranscriptCursor, is_current: Callable[[], bool]) -> bool:
        return await self.history.publish_append(cursor, publication_current=is_current)


class SnapshotHasNewer(MroProjection[bool]):
    """Whether a transcript update leaves unread pages after the returned one."""

    @handles(TranscriptSnapshotUpdate)
    def snapshot(self, update: TranscriptSnapshotUpdate) -> bool:
        return update.page.has_newer

    @handles(TranscriptDraftUpdate)
    def draft(self, update: TranscriptDraftUpdate) -> bool:
        return False


SNAPSHOT_HAS_NEWER = SnapshotHasNewer()


class CommitPlan(ABC):
    """Capture source acquisition and viewport publication together for one read."""

    preparation: type[PreparedCommit]

    def preparation_for_source(self, source: type[PreparedPageCommit]) -> type[PreparedCommit]:
        """A held viewport retains its original paint after a successful read."""
        return PreparedCommit

    def catches_up_at_latest(self, snapshot: object) -> bool:
        """A retained viewport keeps its place; only a following reader jumps past a multi-page gap."""
        return False

    async def read_snapshot[Snapshot](
        self, read: Callable[..., Awaitable[Snapshot]], history: CommittedHistoryBase,
    ) -> Snapshot:
        """The source declares acquisition; its result fixes this read's publication."""
        source = PreparedPageCommit.showing(type(history.page_source).__mro__)
        self.preparation = self.preparation_for_source(source)
        try:
            snapshot = await source.read_snapshot(read, history)
        except TranscriptChanged:
            # A full retry is a replacement, even when the file path is reused
            # and its new cursor contains the old byte offset.
            self.preparation = PreparedPageCommit
            return await PreparedPageCommit.read_snapshot(read, history)
        if self.catches_up_at_latest(snapshot):
            # More than one page accumulated while this tab sat behind: jump straight to
            # the latest window instead of rendering and committing every intermediate page
            # serially; backwards lazy-loading pulls older pages on demand.
            self.preparation = PreparedPageCommit
            return await PreparedPageCommit.read_snapshot(read, history)
        return snapshot

    @abstractmethod
    def current(self, window: ReaderWindow) -> bool:
        pass

    def permits(self, view, candidates: Iterable[object]) -> bool:
        return not view.protected_blocks(candidates)

    def ready(self, history: CommittedHistoryBase) -> bool:
        return history.source_ready

    async def prepare(self, view, history: CommittedHistoryBase,
                      page: TranscriptPage, captured: frozenset[object]) -> PreparedCommit:
        """Share exact wire coverage; each destination owns its render action."""
        sequences = TranscriptCoverage(page.events).sequences
        if history.accepts_commit(page.after):
            required = required_sequences(captured)
            sequences |= history.covered_sequences(required) | frozenset(
                sequence for sequence in required if page.after.covers_incoming(sequence)
            )
            return await self.preparation.capture(view, history, page, sequences)
        return await PreparedPageCommit.capture(view, history, page, sequences)

    def commit(self, prepared: PreparedCommit, cursor: TranscriptCursor) -> None:
        """Apply source metadata only after the final retirement checks."""

    @asynccontextmanager
    async def publication(self, view, prepared: PreparedCommit):
        async with view.window.preserve_history():
            yield

    def finish(self, view, cursor: TranscriptCursor) -> None:
        """A retained viewport does not claim that newer records were painted."""


class FollowTailCommit(CommitPlan):
    def __init__(self, window: ReaderWindow) -> None:
        self.revision = window.scroll_revision

    def current(self, window: ReaderWindow) -> bool:
        return window.follows_tail and window.scroll_revision == self.revision

    def preparation_for_source(self, source: type[PreparedPageCommit]) -> type[PreparedPageCommit]:
        """A following viewport publishes through the same member that acquired it."""
        return source

    def catches_up_at_latest(self, snapshot: object) -> bool:
        return self.preparation.catches_up_at_latest(snapshot)

    def finish(self, view, cursor) -> None:
        view.transcript.binding.painted(view.transcript, cursor)
        view.after_refresh(partial(self.restore_reader, view.window))

    def restore_reader(self, window) -> None:
        # The publication's captured intent owns its deferred layout effect as
        # well. A later scroll or source return cannot inherit an older anchor.
        if self.current(window):
            window.anchor()


class RetainViewportCommit(CommitPlan):
    def current(self, window: ReaderWindow) -> bool:
        # Extending the source leaves the loaded rows and reader position intact.
        # Retirement checks the current viewport again when applying the change.
        return not window.follows_tail

    def permits(self, view, candidates) -> bool:
        candidates = tuple(candidates)
        return super().permits(view, candidates) and not view.blocks_in_viewport(candidates)

    def commit(self, prepared, cursor) -> None:
        prepared.history.retain_committed(cursor)


def commit_plan(window: ReaderWindow) -> CommitPlan:
    return FollowTailCommit(window) if window.follows_tail else RetainViewportCommit()


class CommitTranscript(WorkingTranscript):
    """A commit's advance: its saved rows replace the live blocks captured with its page.

    The live blocks leave in the same tree change that draws the last saved
    row, so no frame shows both copies of the turn, or neither.
    """

    def __init__(self, source: TranscriptState, owner, live_blocks: tuple[object, ...],
                 claims: tuple[CommitClaim, ...]):
        super().__init__(source, owner)
        self.live_blocks = live_blocks
        self.claims = claims
        self.retirement = asyncio.gather()

    async def execute[Result](self, owner, work: Callable[[], Awaitable[Result]]) -> Result | Literal[False]:
        try:
            return await super().execute(owner, work)
        finally:
            await self.retirement

    def arriving(self, prepared: PreparedTranscriptPage, followed_end: bool):
        # Rows its live blocks already showed have not arrived again; every other row has.
        # The live blocks are the commit participants `retirement_candidates` chose.
        return tuple(
            fragment
            for fragment in super().arriving(prepared, followed_end)
            if not any(fragment.shown_live_by(claim) for claim in self.claims)
        )

    def rows_published(self, owner) -> None:
        super().rows_published(owner)
        if self.live_blocks and not NEWER_END.visible_more(owner):
            blocks, self.live_blocks = self.live_blocks, ()
            self.retirement = owner.view.retire_blocks(blocks)


class RefreshTarget:
    """A publication frame or placeholder that can schedule a callback after a refresh."""

    def after_refresh(self, callback: Callable[[], object]) -> None:
        raise NotImplementedError


@dataclass(frozen=True)
class BoundFrame(RefreshTarget):
    binding: BoundView
    owner: TranscriptPresentation
    generation: int

    @classmethod
    def capture(cls, binding: BoundView, owner: TranscriptPresentation, *args, **extra) -> Self:
        return cls(binding, owner, owner.generation, *args, **extra)

    def current(self):
        return (
            self.owner.binding is self.binding
            and self.owner.generation == self.generation
            and self.binding.current()
        )

    async def read_page(self, scope, *, position: PagePosition, limit: PageLimit) -> TranscriptPage:
        return await scope.read_page(self.binding.reader, position=position, limit=limit)

    async def page_files(self, page: TranscriptPage, classes: FragmentClasses) -> PageFiles:
        return await self.binding.reader.page_files(page, partial(
            transcript_file_readers, page.events, resolve_sent=page.resolve_sent_messages,
            classes=classes, owner=page.snapshot.thread.name))

    def after_refresh(self, callback: Callable[[], object]) -> None:
        self.binding.view.after_refresh(callback)

    def painted(self, cursor: TranscriptCursor) -> None:
        if self.current():
            self.owner.displayed_cursor = cursor
            self.binding.view.history_painted()



class CanonicalSourcePublication(MroDispatch, BoundFrame, ABC):
    """An observed source change refreshes source pages, never appends a notice."""

    def __init__(self, binding: BoundView, owner: TranscriptPresentation, generation: int) -> None:
        super().__init__(binding, owner, generation)
        self.thread_scope = binding.thread_scope
        self.destination = binding.window.reader_position
        self.identity: TranscriptReadIdentity
        self.capture_cohort()
        self.plan = commit_plan(binding.window)

    async def read_snapshot(self):
        return await self.plan.read_snapshot(
            partial(
                self.binding.reader.updates, self.thread_scope, self.owner.current_read
            ),
            self.binding.history,
        )

    async def publish_applied(self) -> bool:
        if not self.owner.readable:
            return True
        snapshot = await self.read_snapshot()
        (handler,) = self.handlers_for(snapshot)
        return await handler(snapshot)

    @handles(TranscriptDraftUpdate)
    async def publish_draft(self, snapshot: TranscriptDraftUpdate) -> bool:
        if self.current():
            self.show_draft(snapshot.draft, snapshot.identity)
            self.owner.current_read = Published(snapshot.identity)
        return True

    def show_draft(self, draft: DraftFold | NoDraft, identity: TranscriptReadIdentity) -> None:
        shown = NoDraft() if any(map(covers_live_draft, self.binding.view.live_blocks)) else draft
        self.binding.view.show_draft(shown, identity)

    @handles(TranscriptSnapshotUpdate)
    async def publish_snapshot(self, snapshot: TranscriptSnapshotUpdate) -> bool:
        page = snapshot.page
        self.identity = snapshot.identity
        # The known native cut and its applied original resources meet here.
        # An expired application cannot publish this read; it is not a stale
        # backend revision and must not escape as a failed Textual worker.
        if not await self.capture_application():
            return True
        bound = self.source_bound(page.after)
        if bound != page.after:
            self.owner.demand = COMMIT_DEMAND
            page = await self.owner.get_transcript_page(
                position=snapshot.identity.position.later_only(), limit=Through(bound)
            )
            # Preserve this cut's original cohort across the bounded read.
            if not await self.application_current():
                return True
        published = await self.publish_source_page(page)
        if self.current():
            self.show_draft(snapshot.draft, snapshot.identity)
            if published and bound == snapshot.page.after:
                self.owner.current_read = Published(snapshot.identity)
        if published and self.current():
            self.destination.source_settled(self.binding.window)
        return published

    async def publish_source_page(self, page: TranscriptPage) -> bool:
        self.owner.received(page)
        return True

    def restored(self, owner: TranscriptPresentation, window) -> None:
        """A restored tab publishes its source again."""
        owner.source_requests.submit(self)

    def submit_to(self, requests: SourcePublicationRequests) -> None:
        """Queued now; whether it is still current is decided when it publishes."""
        requests.submit(self)

    def capture_cohort(self) -> None:
        view = self.binding.view
        self.captured = view.turns.owner.captured_snapshot(view.live_blocks)
        self.native_frontier = view.agent_binding.committed_native_output

    def native_current(self) -> bool:
        """Each captured presentation must belong to the acquired saved prefix."""
        return self.current() and all(
            block_claim(widget).accepts_native(widget, self.captured, self.identity)
            for widget in self.binding.view.live_blocks
        )

    def source_bound(self, cursor: TranscriptCursor) -> TranscriptCursor:
        """The mounted main history retains the native prefix the wire cursor lacks."""
        if self.native_current() and not self.binding.view.turns.owner.busy:
            return cursor
        history = self.binding.history
        retained = history.state.coverage.retained_through(history) if history in self.captured else ()
        source = self.native_frontier
        certified = source.prefixes(self.identity, cursor)
        committed = cursor.over_native(retained + certified)
        # A committed round may cover several bounded pages. Its proof allows
        # this whole page; it cannot enlarge the page we are publishing.
        return cursor if cursor.within(committed) else committed

    def source_current(self, cursor: TranscriptCursor) -> bool:
        return self.current() and self.source_bound(cursor) == cursor

    def current(self) -> bool:
        return (
            super().current() and self.thread_scope == self.owner.binding.thread_scope
        )

    async def publish(self) -> bool:
        """Wait for the UI to apply queued messages before acquiring their resources.

        Ordered ACP ingress can already report a settled source while its
        original body messages are still queued on the Conversation. Only that
        native pump can certify that those effects have applied. Reads and
        preparation start after the join, with the same actor and generation.
        """
        if not self.current():
            return True
        if self.binding.view.on_native_pump():
            # A snapshot notification itself runs on this pump. Its existing
            # source worker must perform the join; waiting here blocks the very
            # messages whose resources the source needs to acquire.
            self.owner.source_requests.submit(self)
            return True

        try:
            if await self.capture_application():
                return await self.publish_applied()
        except ReloadRequired:
            # Must precede `ReadAgain`: `ReloadRequired` subclasses `ReadAgain`, so catching
            # `ReadAgain` first left this arm unreachable and kept resending a stale witness.
            # The published witness names a source that is gone, so the resumed operation
            # reads from fresh bounds.
            if self.current():
                self.owner.current_read = NotPublished()
                self.owner.source_requests.defer(self)
                return False
        # No usable source snapshot was acquired. Keep the original operation,
        # mounted history and work slot unchanged until a new observation
        # or the existing preparation completion resumes source work. A read dropped
        # because its observation closed (`ObserverRetired`, a `ReadAgain`) or the
        # connector/observer restarted (`ObservationEnded`, `RouteChangedError`, etc.)
        # defers here instead of failing the publication task and wedging the view.
        except TRANSIENT_SOURCE_ERRORS:
            # The connector or observer restarted: its route is checked again too.
            if self.current():
                self.owner.source_requests.defer(self)
                self.binding.view.app.coordination_access.check_route()
                return False
        except (StaleRevision, ReadAgain):
            if self.current():
                self.owner.source_requests.defer(self)
                return False
        return True

    async def capture_application(self) -> bool:
        """Capture the original applied cohort once its source cut is known."""
        if not await self.application_current():
            return False
        self.capture_cohort()
        return True

    async def application_current(self) -> bool:
        """The original native pump attests applied effects at this source cut."""
        if not self.current():
            return False
        return await self.binding.view.native_applied() and self.current()


class ObservedSourcePublication(CanonicalSourcePublication):
    def __init__(self, binding: BoundView, owner: TranscriptPresentation,
                 generation: int, presentation: ThreadPresentation) -> None:
        super().__init__(binding, owner, generation)
        self.presentation = presentation
        self.agent_binding = binding.view.agent_binding

    async def publish_applied(self) -> bool:
        if self.current() and self.binding.view.agent_binding is self.agent_binding:
            await self.agent_binding.observe_thread_presentation(self.presentation)
        if self.current():
            return await super().publish_applied()
        return True


class Uncaptured(RefreshTarget):
    """What a view that cannot publish captures: never current, never ready to commit, no reader."""

    def current(self) -> bool:
        return False

    def ready_to_commit(self) -> bool:
        return False

    async def read_page(self, scope, *, position: PagePosition, limit: PageLimit) -> TranscriptPage:
        # A page request queued before the view lost its binding: its answer no longer
        # stands, and the request a new binding makes reads again.
        raise ReadAgain()

    async def page_files(self, page: TranscriptPage, classes: FragmentClasses) -> PageFiles:
        """A page read before the view lost its binding is read again, its files with it."""
        raise ReadAgain()

    async def publish(self) -> bool:
        """Nothing to publish: the request is done."""
        return True

    def after_refresh(self, callback: Callable[[], object]) -> None:
        """No view refreshes; a caller checked currency first and never reaches this."""
        raise TranscriptChanged()

    def restored(self, owner: TranscriptPresentation, window) -> None:
        """A restored tab with nothing to publish lets its reader's held place go."""
        window.reader_position.release(window)

    def submit_to(self, requests: SourcePublicationRequests) -> None:
        """Nothing to publish is never queued."""


UNCAPTURED = Uncaptured()



class SourcePublicationRequests:
    """One running read and one coalesced original request, never model state."""

    def __init__(self, owner: TranscriptPresentation) -> None:
        self.owner = owner
        self.pending: deque[CanonicalSourcePublication] = deque(maxlen=1)
        self.worker: PublicationWork = NO_PUBLICATION_WORK
        self.observation = ResourceRelease()

    def request(self, kind: type[CanonicalSourcePublication], *args: ThreadPresentation) -> None:
        self.owner.binding.capture(self.owner, kind, *args).submit_to(self)

    def submit(self, publication: CanonicalSourcePublication) -> None:
        """Keep the original operation when its caller is the native UI pump."""
        self.pending.append(publication)
        self.resume()

    def defer(self, publication: CanonicalSourcePublication) -> None:
        """Retain a busy original read without replacing newer source work."""
        if not self.pending:
            self.pending.append(publication)
        view = publication.binding.view
        access = view.app.coordination_access
        self.observation.close()
        self.observation.enter_context(
            publication.thread_scope.observe(
                view, access, self.thread_rows_changed
            )
        )
        # Resume on bus reconnection even when this thread received no new row since dropping.
        self.observation.callback(
            view.retire_core,
            view.observe_core_callback(
                access.events, CoordinationObserved, self.coordination_observed
            ),
        )

    def thread_rows_changed(self, _change: ThreadRowsChanged) -> None:
        """A subscription only borrows its callback, so this owner holds it as a bound method."""
        self.resume()

    def coordination_observed(self, _change: CoordinationObserved) -> None:
        """Re-establishing coordination wakes a deferred transcript publication."""
        self.resume()

    def resume(self) -> bool:
        """Resume kept work only at an existing source/preparation signal."""
        if not self.pending:
            return False
        if self.worker.is_finished:
            view = self.pending[0].binding.view
            if not view.is_attached:
                return False
            self.observation.close()
            self.worker = view.start_publication(self.publish, exclusive=False)
        return True

    async def publish(self) -> None:
        while self.pending:
            publication = self.pending.popleft()
            if not await publication.publish():
                return

    def cancel(self) -> PublicationWork:
        self.observation.close()
        self.pending.clear()
        work, self.worker = self.worker, NO_PUBLICATION_WORK
        work.cancel()
        return work


class CommitPublication(CanonicalSourcePublication):
    async def read_snapshot(self):
        return await self.plan.read_snapshot(
            partial(self.binding.reader.snapshot, self.thread_scope),
            self.binding.history,
        )

    def current(self) -> bool:
        return super().current() and self.plan.current(self.binding.window)

    def ready_to_commit(self) -> bool:
        if not self.current() or not self.owner.readable:
            return False
        view = self.binding.view
        blocks = view.live_blocks
        if not self.owner.demand.commits(len(blocks), view.MAX_LIVE_BLOCKS):
            return False
        if any(block_claim(child).blocks_commit for child in blocks):
            return False
        potential = tuple(
            item
            for child in blocks
            if child is not self.binding.history
            for item in block_claim(child).retiring(child)
        )
        return self.plan.ready(self.binding.history) and self.plan.permits(
            view, potential
        )

    async def publish_applied(self) -> bool:
        if self.ready_to_commit():
            return await super().publish_applied()
        return True

    async def publish_source_page(self, page: TranscriptPage) -> bool:
        if not self.ready_to_commit():
            return True
        view = self.binding.view
        window = self.binding.window
        # A page cannot replace live blocks posted while its read or fragment
        # preparation is in flight unless it explicitly contains their identity.
        plan, history = self.plan, self.binding.history
        is_current = partial(self.source_current, page.after)
        if not is_current():
            return True
        prepared = await plan.prepare(view, history, page, self.captured)
        if not is_current():
            return True
        evidence = NativeCommitEvidence(
            self.captured,
            prepared.sequences,
            retained=frozenset({prepared.history}),
            native_inputs=TranscriptCoverage(page.events).native_inputs,
            outgoing=prepared.outgoing,
            identity=replace(self.identity, limit=Through(page.after)),
        )
        retired = retirement_candidates(view.live_blocks, evidence)
        if not plan.permits(view, retired):
            return True
        def publication_current():
            return is_current() and plan.permits(view, retired)

        if not await prepared.draw(page.after, publication_current, tuple(retired)):
            return True
        async with AsyncExitStack() as retirement:
            async with window.history_lock:
                async with plan.publication(view, prepared):
                    retired = retirement_candidates(view.live_blocks, evidence)
                    if (
                        not is_current()
                        or history is not self.binding.history
                        or not plan.ready(history)
                        or not plan.permits(view, retired)
                    ):
                        return True
                    plan.commit(prepared, page.after)
                    history.publish_committed()
                    retirement.push_async_callback(_joined, view.retire_blocks(retired))
        if not self.binding.attached():
            return True
        if self.native_current():
            self.owner.demand = CLEAN_PUBLICATION
        plan.finish(view, page.after)
        if page.has_newer:
            self.owner.require_commit()
        return True


async def _joined(work: Awaitable[None]) -> None:
    await work


class ViewBinding(ItemCoverage):
    """The native view's binding and its view-dependent operations."""

    def matches(self, view) -> bool:
        return False

    def bound_to(self, view):
        return view.transcript_binding()

    @property
    def thread_scope(self) -> TranscriptScope:
        return NoTranscript()

    @property
    def coverage(self) -> HistoryCoverage:
        return NO_COVERAGE

    def covers_outgoing(self, message: PublishedSentMessage) -> bool:
        return False

    def covers_input(self, started: InputStartedUpdate) -> bool:
        """Whether saved history already draws the input Core started under this identity.

        A page read can reach the saved input before its start notice reaches
        the conversation. Retirement only removes live blocks that exist when
        a page is accepted, so a start arriving afterwards asks here first.
        """
        return False

    def close_source(self) -> None:
        pass

    def replace_source(self):
        return asyncio.gather()

    @property
    def history(self):
        raise ValueError("Saved history requires a bound view")

    def observe_thread(self, owner: TranscriptPresentation) -> None:
        pass

    def capture[FrameT: BoundFrame](
        self, owner: TranscriptPresentation, kind: type[FrameT], *args: ThreadPresentation
    ) -> FrameT | Uncaptured:
        return UNCAPTURED

    def painted(self, owner: TranscriptPresentation, cursor: TranscriptCursor) -> None:
        pass

    def request(self, owner: TranscriptPresentation) -> None:
        """An unbound presentation has nothing to publish."""

    def cancel_workers(self):
        return ()

    def covered(self, owner: TranscriptPresentation, coverage: CoverageEvent, history):
        return asyncio.gather()

    def reset_reader(self) -> None:
        pass

    async def keep_before_later_history(self, owner: TranscriptPresentation, entry: ChronologicalEntry,
                                       cursor: TranscriptCursor) -> None:
        """An unattached source has no native history to split."""

    @property
    def live_order(self) -> int:
        return 1

    async def restore_documents(self, owner: TranscriptPresentation) -> None:
        pass

    async def restore(self, owner: TranscriptPresentation) -> None:
        pass


class BoundView(ViewBinding):
    @dataclass(frozen=True)
    class Moment(BoundFrame):
        source: SessionScope

        @classmethod
        def capture(cls, binding: BoundView, owner: TranscriptPresentation, **extra) -> Self:
            return super().capture(
                binding,
                owner,
                source=binding.view.query_ancestor(SessionScope),
                **extra,
            )

        def current(self):
            return (
                super().current()
                and self.source.is_current
                and self.source in self.binding.view.ancestors
            )

    @dataclass(frozen=True)
    class Restoration(Moment):
        revision: int

        def current(self):
            return (
                super().current()
                and not self.owner.closed
                and self.binding.window.scroll_revision == self.revision
            )

        def refresh(self, publication) -> None:
            if not self.current():
                return
            publication.restored(self.owner, self.binding.window)

    def __init__(self, view: BoundViewHost) -> None:
        # `view` is typed to the toolkit-neutral host protocol (see
        # client/view_binding_protocols.py). Textual's Conversation satisfies this
        # structurally via DOMNode; Qt's ACP view implements the protocol explicitly on
        # its own host so the same BoundView drives both transcript pipelines.
        self.view, self.window, self.contents = view, view.window, view.contents
        # The view owns which child is its transcript history (TranscriptHistoryContract).
        # Textual's Conversation returns its single TranscriptHistory child; Qt's ACP
        # view returns its QtConversationHistory. BoundView stops reaching into the widget
        # tree so Qt doesn't have to shadow Textual's query_children semantics.
        self._history = view.transcript_history

    def matches(self, view) -> bool:
        return self.view is view

    def bound_to(self, view):
        if not self.matches(view):
            raise ValueError("Transcript already has a native publisher")
        return self

    @property
    def thread_scope(self) -> TranscriptScope:
        view = self.view
        return view.transcript_scope() if view.is_attached else NoTranscript()

    @property
    def reader(self):
        return self.view.app.coordination_access.transcripts

    def current(self):
        return self.view.is_attached and not self.view.is_leaving and self.attached()

    def attached(self) -> bool:
        """Whether the window and the blocks' container are still drawn."""
        return self.window.is_attached and self.contents.is_attached

    @property
    def history(self):
        return self._history

    @property
    def live_order(self) -> int:
        return self.history.conversation_order + 1

    async def keep_before_later_history(self, owner: TranscriptPresentation, entry: ChronologicalEntry,
                                       cursor: TranscriptCursor) -> None:
        history = self.history
        await owner.suspend()
        await history.retire_source(parked=True)
        source = history.page_source
        read_at = cursor.read_position()
        prefix = (
            FrozenClosedHistory(cursor, self.view.app.preparation)
            if read_at is None
            else FrozenSavedPrefix(source, owner, read_at, self.view.app.preparation, fragments=source.fragments)
        )
        prepared = await prefix.latest(history.pages[-1].prepared)
        if not self.current() or self.history is not history:
            prefix.close()
            return
        async with self.window.preserve_history():
            history.page_source = prefix
            history.resume_source()
            if not prepared.same_source(history.pages[-1].prepared):
                await history.show_newest(PreparedReplacementViewportRequest(
                    LatestPosition.hold(self.window), prepared,
                ))
            later = self.view.later_history(
                PreparedTranscriptPage.empty(UnreadTranscriptPage(before=cursor, after=cursor)),
                SavedSuffix(owner, cursor, self.view.app.preparation, after=cursor, fragments=source.fragments),
                entry.conversation_order + 1,
            )
            self._history = later
            await self.view.mount_history(later)
            owner.require_commit()

    def observe_thread(self, owner: TranscriptPresentation) -> None:
        view = self.view
        owner._thread_observation.enter_context(
            self.thread_scope.observe(
                view, view.app.coordination_access, view.thread_observed
            )
        )
        # The shared status may already be published before this view subscribes.
        view.consume_thread_presentation()

    @property
    def coverage(self) -> HistoryCoverage:
        return self.history.state.coverage

    def covers_outgoing(self, message: PublishedSentMessage):
        return self.history.covers_outgoing(message)

    def covers_input(self, started: InputStartedUpdate):
        return self.history.covers_input(started)

    def close_source(self) -> None:
        self.history.close()

    def replace_source(self):
        """Withdraw the old source now; install the identity's reader after joining it."""
        history = self.history
        retirement = history.retire_source()

        async def replace() -> None:
            await retirement
            replacement = self.view.empty_history()
            self._history = replacement
            removal = self.view.remove_history(history)
            # Both native membership changes happen before yielding: callbacks
            # see one active reader while the old tree finishes pruning.
            mounted = self.view.mount_history(replacement, before=history)
            await mounted
            await removal

        return asyncio.gather(replace())

    async def restore_documents(self, owner: TranscriptPresentation) -> None:
        if not self.view.is_attached or not owner.documents:
            return
        moment = self.Moment.capture(self, owner)
        (original,) = owner.documents
        if not moment.current() or original.closed:
            return
        source = await original.for_rebuild()
        if not moment.current():
            if source is not original:
                source.close()
            return
        await self.history.restore_source(source, moment.current)
        if moment.current():
            owner.documents = ()
            if source is not original:
                original.close()

    async def restore(self, owner: TranscriptPresentation) -> None:
        view = self.view
        view.resume_retained_history()
        if not owner.readable:
            return
        moment = self.Restoration.capture(
            self, owner, revision=view.window.scroll_revision
        )
        position = self.window.reader_position
        history = self.history
        if not await history.restore_reader_ranges(position.ranges, moment.current):
            return
        if not moment.current():
            return
        await self.reveal_retained(owner, history)
        view.refresh_native_projection()
        publication = self.capture(owner, CanonicalSourcePublication)
        view.after_refresh(partial(moment.refresh, publication))

    async def reveal_retained(self, owner: TranscriptPresentation, history) -> None:
        view = self.view
        if not view.is_attached:
            return
        self.painted(owner, history.page_source.through)
        view.refresh_session_summary()

    def capture[FrameT: BoundFrame](
        self, owner: TranscriptPresentation, kind: type[FrameT], *args: ThreadPresentation
    ) -> FrameT | Uncaptured:
        view = self.view
        if not view.is_attached or view.is_leaving:
            return UNCAPTURED
        return kind.capture(self, owner, *args)

    def painted(self, owner: TranscriptPresentation, cursor: TranscriptCursor) -> None:
        frame = BoundFrame.capture(self, owner)
        self.view.after_refresh(partial(frame.painted, cursor))

    def request(self, owner) -> None:
        view = self.view
        if not view.is_attached:
            return
        owner.worker = view.start_publication(partial(owner.published, view, CommitPublication), exclusive=True)

    def cancel_workers(self):
        return self.view.cancel_publications()

    def covered(self, owner: TranscriptPresentation, coverage: CoverageEvent, history):
        view = self.view
        if history in view.live_blocks:
            owner.events.publish(coverage)
            blocks = view.live_blocks
            candidates = retirement_candidates(
                blocks,
                CommitEvidence(
                    frozenset(),
                    frozenset(coverage.sequences)
                    | history.covered_sequences(
                        frozenset(
                            sequence
                            for child in blocks
                            for sequence in block_claim(child).required_sequences
                        )
                    ),
                    retained=frozenset({history, self.history}),
                    native_inputs=coverage.native_inputs,
                    outgoing=history.outgoing_coverage,
                ),
            )
            protected = view.protected_blocks(candidates)
            retirement = view.retire_blocks([child for child in candidates if child not in protected])

            async def complete() -> None:
                await retirement
                view.refresh_session_summary()

            return asyncio.gather(complete())
        return asyncio.gather()

    def reset_reader(self) -> None:
        self.window.reader_position = TailPosition()


class PublicationDemand:
    """What the transcript owes its view: nothing, a refresh, or a commit."""

    pending = False

    def changed(self, cursor: TranscriptCursor) -> PublicationDemand:
        return COMMIT_DEMAND if cursor.requires_commit() else REFRESH_DEMAND

    def commits(self, live_blocks: int, limit: int) -> bool:
        return False

    def permits_retry(self, owner: TranscriptPresentation) -> None:
        """Whether this publication demand permits retrying a commit."""
        pass


class CleanDemand(PublicationDemand):
    """Nothing changed since the last publication."""


class PendingDemand(PublicationDemand):
    """Changed rows await publication."""

    pending = True

    def permits_retry(self, owner: TranscriptPresentation) -> None:
        if not owner.worker.is_finished:
            return
        if owner.binding.capture(owner, CommitPublication).ready_to_commit():
            owner.binding.request(owner)


class RefreshDemand(PendingDemand):
    """Changed rows await publication; a commit waits for the live-block limit."""

    def commits(self, live_blocks: int, limit: int) -> bool:
        return live_blocks >= limit


class CommitDemand(PendingDemand):
    """Changed rows must be committed at the next publication."""

    def changed(self, cursor: TranscriptCursor) -> PublicationDemand:
        return self

    def commits(self, live_blocks: int, limit: int) -> bool:
        return True


CLEAN_PUBLICATION = CleanDemand()
REFRESH_DEMAND = RefreshDemand()
COMMIT_DEMAND = CommitDemand()


class TranscriptPresentation(TranscriptPages, EntryPlacement):
    """Owns the transcript document; attached native publishers can be replaced."""

    def __init__(self) -> None:
        self.binding: ViewBinding = ViewBinding()
        self.documents: tuple[PreparedPageSource, ...] = ()
        self.closed = False
        self.generation = 0
        self.demand: PublicationDemand = CLEAN_PUBLICATION
        self.displayed_cursor: TranscriptCursor = UnreadTranscriptCursor()
        self.observed_cursor: TranscriptCursor = UnreadTranscriptCursor()
        self.current_read: TranscriptPublicationState = NotPublished()
        self.worker: PublicationWork = NO_PUBLICATION_WORK
        self.source_requests = SourcePublicationRequests(self)
        self._thread_observation = ResourceRelease()
        self.events = CoreEventStream(self)

    @property
    def latest_cursor(self) -> TranscriptCursor:
        return self.observed_cursor.read_position() or self.displayed_cursor

    @property
    def live_order(self) -> int:
        return self.binding.live_order

    async def keep_before_later_history(self, entry: ChronologicalEntry, cursor: TranscriptCursor) -> None:
        await self.binding.keep_before_later_history(self, entry, cursor)

    def bind(self, view) -> ViewBinding:
        if self.closed:
            raise ValueError("Transcript lifetime has ended")
        binding = self.binding.bound_to(view)
        if binding is not self.binding:
            self.invalidate_publications()
            self.current_read = NotPublished()
            self.binding = binding
            self.bind_thread_observation()
        return binding

    def bind_thread_observation(self) -> None:
        """Replace the observation when the owning session changes history source."""
        self._thread_observation.close()
        self.binding.observe_thread(self)

    def _unbind_view(self) -> None:
        self._thread_observation.close()
        self.binding = ViewBinding()

    @property
    def readable(self) -> bool:
        return self.binding.thread_scope.readable

    async def get_transcript_page(
        self, *, position: PagePosition = LatestPage(), limit: PageLimit = AtFrontier(),
    ) -> TranscriptPage:
        frame = self.binding.capture(self, BoundFrame)
        scope = self.binding.thread_scope
        page = await frame.read_page(scope, position=position, limit=limit)
        if self.binding.thread_scope != scope:
            raise ReadAgain()
        return page

    async def page_files(self, page: TranscriptPage, classes: FragmentClasses) -> PageFiles:
        return await self.binding.capture(self, BoundFrame).page_files(page, classes)

    @property
    def retained_source_bytes(self) -> int:
        return sum(source.retained_source_bytes for source in self.documents)

    def received(self, page: TranscriptPage) -> None:
        """A read page resumes parked history; a commit adds what the history lacks."""
        history = self.binding.history
        history.state.validate_snapshot(history, page)
        if not history.page_source.contains(page.after):
            self.require_commit()

    @property
    def coverage(self) -> HistoryCoverage:
        return self.binding.coverage

    def invalidate_publications(self) -> None:
        """Revoke in-flight view work without forgetting its published source."""
        self.generation += 1

    async def published(self, view: BoundViewHost, kind: type[CanonicalSourcePublication]) -> None:
        """Run one window publication; once its worker has stopped, publish what it left pending.

        One that failed leaves its demand for the next signal (a change of the thread, or the bus
        observed again): asked again at once, what failed fails as fast as it is asked; the phone
        failed one some thirty times in two seconds (2026-11-30)."""
        stopped = partial(view.call_later, self.window_work_stopped, view.current_publication())
        try:
            await self.publish(kind)
        except Exception:
            raise
        except BaseException:
            stopped()
            raise
        stopped()

    def window_work_stopped(self, worker: object) -> None:
        # A superseded worker leaves the retry to the one that replaced it.
        if self.worker.runs(worker):
            self.retry()

    async def publish(self, kind: type[CanonicalSourcePublication], *args: ThreadPresentation) -> bool:
        publication = self.binding.capture(self, kind, *args)
        if publication.current():
            return await publication.publish()
        return True

    def changed(self, cursor: TranscriptCursor) -> None:
        self.observed_cursor = cursor
        self.invalidate_publications()
        self.demand = self.demand.changed(cursor)
        self.binding.request(self)

    def require_commit(self) -> None:
        self.invalidate_publications()
        self.demand = COMMIT_DEMAND
        self.binding.request(self)

    async def mark_read(
        self, through: TranscriptCursor, acknowledge: Callable[[TranscriptCursor], None], selected: Callable[[], bool]
    ) -> None:
        """A replaced source gets one fresh painted cursor, never a fatal read worker.

        An acknowledgement is in-flight view work: if this source's work was revoked
        while it ran (suspended, retired, closed or changed), the work that replaced it
        paints and acknowledges its own cursor, so a stale one asks for nothing."""
        generation = self.generation
        try:
            await self.binding.view.app.preparation.run_thread(acknowledge, through)
        except TranscriptChanged:
            if self.generation != generation:
                return
            try:
                fresh = await self.refresh_cursor()
                if selected():
                    await self.binding.view.app.preparation.run_thread(acknowledge, fresh)
            except TranscriptChanged as error:
                if selected():
                    self.require_commit()
                    self.binding.view.app.show_error(
                        error, "Saved history reloading", severity="warning"
                    )

    async def refresh_cursor(self) -> TranscriptCursor:
        """Commit and return the cursor from the resulting painted transcript."""
        self.require_commit()
        frame = self.binding.capture(self, BoundFrame)
        # A frame stops being current only for good: one that is not now never publishes.
        if not frame.current():
            raise TranscriptChanged()
        await self.worker.settled()
        if not frame.current():
            raise TranscriptChanged()
        ready = asyncio.get_running_loop().create_future()
        frame.after_refresh(lambda: ready.set_result(self.displayed_cursor))
        cursor = await ready
        if cursor.requires_commit():
            raise TranscriptChanged()
        return cursor

    def retry(self) -> None:
        if self.source_requests.resume():
            return
        self.demand.permits_retry(self)

    def source_work_finished(self, view) -> None:
        if self.binding.matches(view):
            self.retry()

    async def close(self) -> None:
        self.closed = True
        try:
            async with AsyncResourceRelease() as release:
                release.callback(self.binding.close_source)
                release.callback(self._close_documents)
                await self.suspend()
        finally:
            self._unbind_view()
            self.displayed_cursor = UnreadTranscriptCursor()

    def _close_documents(self) -> None:
        documents, self.documents = self.documents, ()
        with ResourceRelease() as release:
            for source in reversed(documents):
                release.callback(source.close)

    async def detach(self, view) -> None:
        """A view-owned transcript has no remaining consumer after detach."""
        if self.binding.matches(view):
            await self.close()

    async def suspend(self) -> None:
        """Revoke in-flight publications while retaining this source's mounted frontier."""
        self.invalidate_publications()
        work, self.worker = self.worker, NO_PUBLICATION_WORK
        for joined in (work, self.source_requests.cancel(), *self.binding.cancel_workers()):
            await joined.joined()

    def retire_presentations(
        self, contents, output: LiveOutput, candidates: Sequence[object]
    ) -> Awaitable[object]:
        """Withdraw covered native paint now; join teardown outside source locks.

        CommitEvidence has already selected these exact resources. Their native
        display lifetime ends synchronously, so accepted saved rows cannot paint
        alongside them while an original stream finishes its paged publication.
        The separate teardown task handles cancellation; source transactions
        register its completion outside their mutation locks.
        """
        if not candidates:
            return asyncio.gather()

        if any(candidate.display for candidate in candidates):
            # Their rows leave the window now; the reader stays on theirs.
            contents.query_ancestor(PagedReader).keep_reader()
        for candidate in candidates:
            candidate.display = False
        retirement = asyncio.create_task(
            self._retire_presentations(contents, output, candidates),
            name="accepted source retirement",
        )
        return asyncio.gather(join_retirement(retirement))

    async def _retire_presentations(self, contents, output: LiveOutput, candidates: Sequence[object]) -> None:
        try:
            await output.retire_presentations(candidates)
        finally:
            await contents.remove_children(candidates)


class SessionTranscriptPresentation(TranscriptPresentation):
    """The operational session retains its source after native view eviction."""

    @asynccontextmanager
    async def changing_source(self, origin: SessionOrigin):
        """Replace source resources when the logical session changes source.

        The origin also exists while its native view is evicted. Connection
        creation, attachment and readiness do not replace that history source.
        """
        previous = origin.transcript_scope()
        try:
            yield
        finally:
            if origin.transcript_scope() != previous:
                self._thread_observation.close()
                self.source_requests.cancel()
                self.invalidate_publications()
                self.current_read = NotPublished()
                self._close_documents()
                self.demand = CLEAN_PUBLICATION
                self.displayed_cursor = UnreadTranscriptCursor()
                self.observed_cursor = UnreadTranscriptCursor()
                work, self.worker = self.worker, NO_PUBLICATION_WORK
                work.cancel()
                # A different origin does not authorize reusing these pages.
                # Withdraw every old source before joining any cancelled work.
                replacement = self.binding.replace_source()
                self.binding.reset_reader()
                await replacement
                self.bind_thread_observation()

    async def detach(self, view) -> None:
        if not self.binding.matches(view):
            return
        self._thread_observation.close()
        await self.suspend()
        if self.closed or not self.binding.matches(view):
            return
        generation = self.generation
        history = self.binding.history
        documents = await history._source_state.retirement_source().coverage.retire(history)
        if self.closed or not self.binding.matches(view) or self.generation != generation:
            for source in documents:
                source.close()
            return
        self._close_documents()
        self.documents = documents
        self._unbind_view()
        self.displayed_cursor = UnreadTranscriptCursor()
