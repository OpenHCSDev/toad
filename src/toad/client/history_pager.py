"""A history's pages within its reader window, as every frontend pages them.

The pager reads one source range per pass at the end the reader travels toward, keeps
the fragments the reader sees and evicts the rest, publishes the newest rows as one
destination, and follows the end while the reader does. Read-ahead measures the
reader's travel and predicts how far ahead to prepare. The frontend draws the pages,
measures rows and owns the scroll widget; this module imports no toolkit.
"""
import asyncio
from abc import abstractmethod
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import AsyncExitStack
from dataclasses import dataclass, replace
from dataclasses import dataclass
from functools import partial
from itertools import islice
from typing import ClassVar

from agent_comms.execution.transcript_sources import TranscriptCursor
from agent_comms.transcript.transcript_wire import TranscriptPage
from agent_comms.ui_model.message_category import MessageCategory, all_categories

from agent_comms.messaging.message_reference import MessageReference
from toad.client.fragment_parts import FragmentKey
from toad.client.fragments import HistoryFragment
from toad.client.history_preparation import (
    NEWER_END,
    OLDER_END,
    HistorySourceSnapshot,
    PageEnd,
)
from toad.client.paging_window import PagingWindow
from toad.client.prepared_page import (
    DrawnPage,
    PreparedTranscriptPage,
)
from toad.client.presentation_budget import PresentationBudget
from toad.client.row_preparation import (
    MeasuresFragments,
    _DrawingStopped,
)
from toad.client.source_resumption import ResumesSource
from toad.client.history_state import (
    TRANSIENT_SOURCE_ERRORS,
    LatestViewportRequest,
    LatestViewportState,
    LiveTranscript,
    NoLatestRequest,
    ParkedSourceTranscript,
    ReplacementViewportRequest,
    RetiredSourceTranscript,
    SourceWork,
    TranscriptState,
    WorkingTranscript,
)
from toad.client.prepared_pages import (
    ClosedHistory,
    PreparedPageSource,
)
from toad.client.reader_position import (
    FragmentNotLoaded,
    LatestPosition,
    ReaderPage,
)
from toad.client.resource_release import ResourceRelease
from toad.core.source_events import TranscriptSourceWorkFinished
from toad.transcript_filter import FilterState


@dataclass(frozen=True)
class NewDestination:
    """A latest-destination range no mounted page draws yet: a new page is acquired for it."""

    prepared: PreparedTranscriptPage

    async def page_view(self, history, acquisition: AsyncExitStack, views, current, edge) -> DrawnPage:
        return await acquisition.enter_async_context(type(edge).acquire(
            history, self.prepared, end=OLDER_END, pages=views, current=current,
        ))

    def keep(self, current: Callable[[], bool]) -> None:
        """A new page already holds exactly this range."""


@dataclass(frozen=True)
class KeptDestination(NewDestination):
    """A mounted page already draws this source: it keeps its fragments, prepared lines and documents."""

    view: DrawnPage

    async def page_view(self, history, acquisition: AsyncExitStack, views, current, edge) -> DrawnPage:
        return self.view

    def keep(self, current: Callable[[], bool]) -> None:
        if not self.view.prepared.replace_range(
            self.view, slice(self.prepared.start, self.prepared.stop), current,
        ):
            raise _DrawingStopped
        self.view.prepared.page = self.prepared.page


@dataclass(frozen=True, slots=True)
class ReadAheadRequest:
    """One in-flight read-ahead request on an edge page and adjacent transport page."""

    scope: object
    end: PageEnd
    local_boundary: int | None
    next_cursor: object
    depth: int

    def covers(self, other: ReadAheadRequest, local_budget: int) -> bool:
        """Whether this in-flight request already covers `other`'s scope, end, depth, and
        imminent local window so starting `other` would cancel and duplicate worker batches."""
        if self.scope != other.scope or self.end is not other.end:
            return False
        if self.depth < other.depth:
            return False
        if other.local_boundary is None:
            return self.next_cursor == other.next_cursor
        if self.local_boundary is None:
            return False
        return abs(other.local_boundary - self.local_boundary) < max(1, local_budget // 2)


class HistoryPager(ResumesSource, MeasuresFragments):
    """One history's pages of one source, within a reader window.

    The frontend's history answers the hooks below with its widgets: which window holds
    it, how a page is drawn, measured, shown and retired, and when the next frame comes.
    A plain parent beside the native history, so its hooks are declared without ABC's
    metaclass; NativePager declares what the toolkit's own base answers.
    """

    DEFAULT_BUDGET = PresentationBudget(max_items=240)

    pages: deque[DrawnPage]
    _source_state: TranscriptState
    filter: FilterState
    budget: PresentationBudget
    page_view_type: type[DrawnPage]
    _read_ahead_key: ReadAheadRequest | None

    # What the frontend's history answers

    @property
    @abstractmethod
    def window(self) -> PagingWindow: ...

    def window_shown(self) -> None:
        """The window's shown rows changed (a scroll offset or a committed layout); a pager
        that draws no bus messages has nothing to do with that."""

    @property
    @abstractmethod
    def can_draw_on_screen(self) -> bool: ...

    @property
    @abstractmethod
    def source_identity(self) -> object: ...

    @abstractmethod
    def source_snapshot(self) -> HistorySourceSnapshot: ...

    def followed_here(self) -> None:
        """Register with the window drawing these pages."""
        self.window.histories.add(self)

    @abstractmethod
    def request_preparation(self) -> None:
        """Prepare this source's viewport on the next frame."""

    @abstractmethod
    def visible_fragments(self) -> tuple[HistoryFragment, ...]: ...

    @abstractmethod
    def prepare_visible_pages(self) -> None:
        """Let the pages on screen consume the geometry just committed."""

    async def prepare_fragments(self, fragments: tuple[HistoryFragment, ...], current: Callable[[], bool], *,
                                selected: frozenset[type[MessageCategory]], target: MeasuresFragments) -> None:
        """Render fragments against the native destination before they are measured, including
        before history is mounted: a row first drawn plain and rewrapped when its styled rows
        landed moves every row under it.

        The shown fragments still waiting at the destination's measure go through the
        destination's one loop (`HoldsRows.render_and_hold`), a budget's batch at a time."""
        if not target.measurable:
            return
        await target.render_and_hold(
            (unit for fragment in fragments if fragment.shown_in(selected)
             for unit in target.unprepared(fragment)),
            self.budget.batch_items, current)

    def page_holding(self, key: FragmentKey) -> ReaderPage:
        """The loaded page holding this source occurrence; absence is an invalid request."""
        for page in self.pages:
            if any(candidate.key == key for candidate in page.prepared.fragments_in_range):
                return page
        raise FragmentNotLoaded("No loaded page holds the requested fragment")

    def hold_arrival(self, arrivals: tuple[HistoryFragment, ...]) -> None:
        """The latest shown arriving message places a following reader, from its head when it is
        taller than the window: a burst shows its most recent message."""
        window = self.window
        if not window.shown:
            return
        shown = [fragment for fragment in arrivals
                 if fragment.shown_in(self.page_holding(fragment.key).visible_categories)]
        if not shown:
            return
        latest = shown[-1].source_identity
        head = next(fragment for fragment in shown if fragment.source_identity == latest)
        window.reader_position = window.reader_position.arrived(self.page_holding(head.key), head.key)

    @abstractmethod
    def _update_edges(self) -> None:
        """Show or hide the controls at each end for rows not loaded yet."""

    def read_ahead(self, work: Callable[[], Awaitable[object]]) -> None:
        """Run one read-ahead of the next page, replacing a running one."""
        self.run_worker(work, group="transcript-read-ahead", exclusive=True, exit_on_error=False)

    def start_read_ahead(self, page: TranscriptPage, end: PageEnd, *, depth: int = 1) -> None:
        """Warm imminent unmounted fragments of the current edge page first, then the adjacent
        transport page and its entry fragments (and when moving fast, `depth > 1`, the page
        beyond it too) — skipping duplicate restarts when an in-flight prefetch already covers
        the same scope/end or imminent local window."""
        source = self.page_source
        local_boundary = (
            end.edge((edge.start, edge.stop))
            if self.pages and end.can_extend(edge := end.edge(self.pages).prepared)
            else None
        )
        has_next = source.has_more(end, page)
        if local_boundary is None and not has_next:
            return
        next_cursor = end.adjacent(page).cursor if has_next else None
        local_budget = self.budget.batch_items
        request = ReadAheadRequest(source.scope, end, local_boundary, next_cursor, depth)
        active = self._read_ahead_key
        if active is not None and active.covers(request, local_budget):
            return
        self._read_ahead_key = request
        self.read_ahead(partial(
            self._prefetch_ahead, self.source_snapshot(), source, page, end, depth, request,
        ))

    async def _prefetch_ahead(
        self,
        snapshot: HistorySourceSnapshot,
        source: PreparedPageSource,
        page: TranscriptPage,
        end: PageEnd,
        depth: int,
        key: ReadAheadRequest,
    ) -> None:
        try:
            current = lambda: snapshot.current(self) and self.page_source is source
            local_budget = self.budget.batch_items
            local_remaining = 0
            if self.pages and self.measurable:
                edge = end.edge(self.pages).prepared
                if end.can_extend(edge):
                    boundary = end.edge((edge.start, edge.stop))
                    local_remaining = end.edge((edge.start, len(edge.fragments) - edge.stop))
                    local_sample = tuple(
                        edge.fragments[index]
                        for index in islice(end.indices(edge, boundary), local_budget)
                    )
                    if local_sample:
                        await self.prepare_fragments(
                            local_sample, current, target=self, selected=self.selected_categories,
                        )
                        if not current():
                            return
            if not source.has_more(end, page):
                return
            if local_remaining > local_budget and depth <= 1:
                return
            next_page = await source.prepare_next_page(page, end)
            if next_page is None or not current():
                return
            tasks: list[Awaitable[object]] = []
            if next_page.fragments and self.measurable:
                entry = end.boundary(next_page)
                sample = tuple(
                    next_page.fragments[index]
                    for index in islice(end.indices(next_page, entry), self.budget.batch_items)
                )
                if sample:
                    tasks.append(self.prepare_fragments(
                        sample, current, target=self, selected=self.selected_categories,
                    ))
            if depth > 1 and source.has_more(end, next_page.page):
                tasks.append(source.prepare_next(next_page.page, end))
            if tasks:
                await asyncio.gather(*tasks)
        except TRANSIENT_SOURCE_ERRORS:
            return
        finally:
            if self._read_ahead_key == key:
                self._read_ahead_key = None

    @abstractmethod
    def cancel_work(self) -> list:
        """Cancel this history's running source work; return what to join."""

    @abstractmethod
    def joined(self, workers: list) -> Awaitable[None]:
        """Join cancelled work independently of the caller."""

    @classmethod
    def initial_state(cls, view) -> TranscriptState:
        return LiveTranscript()

    def __init__(self, *args, source_state: TranscriptState, page_source: PreparedPageSource, **kwargs):
        self._source_state = source_state
        self._generation = 0
        self.page_source = page_source
        self._source_observation = ResourceRelease()
        self.latest: LatestViewportState = NoLatestRequest()
        self._read_ahead_key: ReadAheadRequest | None = None
        super().__init__(*args, **kwargs)

    @property
    def state(self) -> TranscriptState:
        return self._source_state.observed(self)

    def _require_can_draw(self) -> None:
        if not self.state.can_draw:
            raise _DrawingStopped

    @property
    def blocks_visible_read(self) -> bool:
        """Source mutation, remaining tail and filtering govern acknowledgement."""
        return self.state.blocks_visible_read(self)

    @property
    def source_ready(self) -> bool:
        return self.state.source_ready(self)

    def reserve_source_work(
        self, operation: type[WorkingTranscript] | partial[WorkingTranscript] = WorkingTranscript
    ) -> WorkingTranscript:
        operation = self._source_state.reserve(self, operation)
        self._source_state = operation
        return operation

    def schedule_source_work(self, work) -> SourceWork:
        """Own source I/O on the pager worker, never its caller's event pump."""
        return self.state.schedule_work(self, work)

    def observe_source(self) -> None:
        self.followed_here()
        self.request_preparation()

    def close(self) -> None:

        source = self.page_source
        source.close()
        self.page_source = ClosedHistory(source.through, source.runtime)

    async def close_source_reader(self) -> None:
        """Close source subscriptions without releasing the separately held pages."""

    def request_page(self, end) -> None:
        self.schedule_source_work(partial(self._prepare_edge, end))

    @property
    def follows_source_tail(self) -> bool:
        return self.window.follows_tail

    def has_more(self, end: PageEnd) -> bool:
        page = end.edge(self.pages).prepared
        return end.can_extend(page) or self.page_source.has_more(end, page.page)

    async def _prepare_edge(self, end) -> None:
        """Load one source range per pass, so a catch-up forms across frames.

        Looping here until the edge is satisfied loads the whole missed run in one
        worker pass, without returning to the event pump until it is done: a reader
        who comes back sees nothing, then everything. Asking the next frame for the
        rest lets the messages form as they arrive, and the same total number of
        pages is read either way.
        """
        snapshot = self.source_snapshot()
        if snapshot.current(self) and await self._load_page(end):
            self.request_preparation()

    def request_latest(self, destination: LatestPosition) -> None:
        # End supersedes any admitted edge publication. Its worker may finish
        # the source read, but the old snapshot cannot paint an intermediate page.
        self._generation += 1
        self.state.request_latest(self, LatestViewportRequest(destination))

    def _publish_arrivals(
        self,
        arrivals: tuple[HistoryFragment, ...],
        *,
        continuing: tuple[HistoryFragment, ...] = (),
    ) -> None:
        """One unified arrival publication sequence shared by incremental appends
        (`_load_page`) and source replacements (`_publish_latest` / `show_newest`)."""
        self.hold_arrival(arrivals)
        self.repaint(arrivals, continuing=continuing)

    def _capture_arrival_context(
        self, *, animates: bool, has_explicit_arrivals: bool = False,
    ) -> tuple[frozenset[object] | None, tuple[HistoryFragment, ...]]:
        """Capture currently drawn keys and active arrivals before a tail replacement."""
        was_following = self.follows_source_tail
        previous_keys = (
            frozenset(fragment.key for page in self.pages for fragment in page.prepared.fragments_in_range)
            if (not has_explicit_arrivals and not self.undrawn and was_following and animates)
            else None
        )
        active_arrivals = self.window.arrival_keys() if was_following else frozenset()
        retained = (
            tuple(fragment for page in self.pages for fragment in page.prepared.fragments_in_range
                  if fragment.key in active_arrivals)
            if active_arrivals else ()
        )
        return previous_keys, retained

    async def jump_latest(
        self,
        request: LatestViewportRequest,
        publication_current: Callable[[], bool] = lambda: True,
        *,
        arrivals: tuple[HistoryFragment, ...] = (),
        continuing: tuple[HistoryFragment, ...] = (),
        previous_keys: frozenset[object] | None = None,
    ) -> bool:
        """Publish one destination using its captured source and reader position.

        A preceding page's restoration may have left the window off its tail.
        Apply the still-current destination before its source read, then finish
        native geometry after publication. Neither restoration is another user
        scroll; movement during I/O invalidates the captured request revision.
        """
        if not request.current(self.window):
            return False
        if not self.can_draw_on_screen:
            self.latest = request.defer(self)
            return False
        request.restore(self.window)
        snapshot = self.source_snapshot()
        current = lambda: snapshot.current(self) and request.current(snapshot.window) and publication_current()
        with request.reading(self) as (source, release):
            prepared = await request.page(self, source)
            if await self._publish_latest(
                current, source, prepared, release,
                arrivals=arrivals, continuing=continuing, previous_keys=previous_keys,
            ):
                # Capture the source accepted with the destination's pages.
                self.call_after_refresh(self._complete_latest, self.source_snapshot(), request)
                return True
        self.latest = request.defer(self)
        return False

    async def publish_held_latest(self, publication_current: Callable[[], bool] = lambda: True) -> bool:
        """Publish the newest rows, holding the reader on them until their source settles."""
        previous_keys, retained = self._capture_arrival_context(animates=True)
        return await self.jump_latest(
            LatestViewportRequest(LatestPosition.hold(self.window)),
            publication_current,
            continuing=retained,
            previous_keys=previous_keys,
        )

    async def _publish_latest(
        self,
        current: Callable[[], bool],
        source: PreparedPageSource,
        prepared: PreparedTranscriptPage,
        release: ResourceRelease,
        *,
        arrivals: tuple[HistoryFragment, ...] = (),
        continuing: tuple[HistoryFragment, ...] = (),
        previous_keys: frozenset[object] | None = None,
    ) -> bool:
        """Prepare the bottom destination, keeping views of unchanged source pages."""
        window = self.window
        edge = self.pages[-1]
        latest = prepared
        opening = not self.draws_rows
        rows, limit = (window.first_paint_limits(self.budget) if opening
                       else window.latest_limits(self.budget))
        wave_size = (self.budget.first_paint_batch_items if opening
                     else 2 * self.budget.batch_items)
        pages_read = 1
        destination: list[NewDestination] = []
        while rows > 0 and limit > 0:
            existing = next((KeptDestination(prepared, view) for view in self.pages
                             if view.prepared.same_source(prepared)), NewDestination(prepared))
            rows -= await prepared.prepare_rows(
                self, current, target=self, selected=self.selected_categories,
                boundary=len(prepared.fragments), end=OLDER_END,
                rows_needed=rows, limit=limit, wave_size=wave_size,
            )
            if not current():
                return False
            take = prepared.stop - prepared.start
            if take:
                destination.insert(0, existing)
            limit -= take
            if rows <= 0:
                break
            if not window.presentation_budget.can_continue_destination(
                pages_read, opening=opening, has_older=source.has_older(prepared.page), limit=limit,
            ):
                break
            prepared = (await source.get(OLDER_END.adjacent(prepared.page))).for_view()
            pages_read += 1
        async with window.history_lock:
            if not current() or self.pages[-1] is not edge:
                return False
            async with window.preserve_history():
                previous = tuple(self.pages)
                views = deque()
                if not destination:
                    # An empty answer is published too: the edge draws nothing,
                    # at its end. `latest` was never ranged by the loop above.
                    latest.set_fragment_range(slice(len(latest.fragments), len(latest.fragments)))
                    destination.append(NewDestination(latest))
                try:
                    async with AsyncExitStack() as acquisition:
                        for target in reversed(destination):
                            views.appendleft(await target.page_view(self, acquisition, views, current, edge))
                        # Keep existing fragments, prepared lines and documents.
                        for target in destination:
                            target.keep(current)
                        previous_source = self.page_source
                        self.page_source, self.pages = source, views
                        source.through = latest.page.after
                        release.pop_all()
                        if previous_source is not source:
                            release.callback(previous_source.close)
                            self.filter = self.filter.changed()
                except _DrawingStopped:
                    return False
                retired = tuple(page for page in previous if page not in views)
                for page in retired:
                    page.display = False
                self._update_edges()
                if not arrivals and previous_keys is not None and self.pages:
                    arrivals = tuple(
                        fragment
                        for fragment in self.pages[-1].prepared.fragments_in_range
                        if fragment.key not in previous_keys
                    )
                if arrivals or continuing:
                    self._publish_arrivals(arrivals, continuing=continuing)
                self.rows_published()
                await self.remove_children(retired)
            if self.pages and (
                OLDER_END.can_extend(self.pages[0].prepared)
                or source.has_older(self.pages[0].prepared.page)
            ):
                # Warm remaining unmounted fragments on the first page (and the adjacent
                # transport page when near the edge) right after open so the first upward
                # flick never stalls cold.
                self.start_read_ahead(self.pages[0].prepared.page, OLDER_END, depth=1)
            return True

    @property
    def drawn_end_more(self) -> bool:
        """Rows below the drawn end that the reader was already shown exist: prepared ones, or a known newer page.

        Source rows a commit adds beyond the drawn end are not among them; they arrive.
        """
        edge = self.pages[-1].prepared
        return NEWER_END.can_extend(edge) or edge.page.has_newer

    async def publish_append(self, through: TranscriptCursor, publication_current: Callable[[], bool]) -> bool:
        """A commit may retire live blocks only after publishing its destination.

        extend also serves held readers: its True can mean access advanced
        without new paint. A followed commit must instead finish a known gap
        through the existing bounded destination owner before reporting success.
        """
        if not await self.extend(through, publication_current):
            return False
        if not publication_current():
            return False
        if self.drawn_end_more:
            if not await self.publish_held_latest(publication_current):
                return False
        return (publication_current() and not self.drawn_end_more
                and self.pages[-1].prepared.page.after.same_position(through))

    async def extend(self, through, publication_current: Callable[[], bool] = lambda: True) -> bool:
        """Extend source access, preserving held readers that have not drawn its end."""
        if not publication_current():
            return False
        self.page_source.through = through
        edge = self.pages[-1]
        if edge.prepared.page.after == self.page_source.through:
            return True
        if self.drawn_end_more:
            if await self.window.reader_position.source_arrived(self):
                return True
            if not edge.prepared.page.has_newer:
                edge.prepared.page = replace(edge.prepared.page, has_newer=True)
            return True
        snapshot = self.source_snapshot()
        prepared = await self.page_source.get(NEWER_END.adjacent(edge.prepared.page))
        if not await self.source_is_current(snapshot) or not publication_current():
            return False
        if self.pages[-1] is not edge:
            return False
        if not await self.page_source.accept_page(self, edge, prepared):
            return False
        if not prepared.fragments:
            NEWER_END.advance_empty(edge.prepared, prepared)
        elif not self.window.follows_tail:
            edge.prepared.page = replace(edge.prepared.page, has_newer=True)
            self._update_edges()
        elif prepared.page.has_newer:
            # More than one page accumulated while this tab sat behind: skip rendering
            # the stale intermediate page and jump straight to the latest window;
            # backwards lazy-loading pulls older pages on demand.
            edge.prepared.page = replace(edge.prepared.page, has_newer=True)
            self._update_edges()
            await self.publish_held_latest(publication_current)
        else:
            await self._load_page(NEWER_END, publication_current)
            if not snapshot.current(self) or not publication_current():
                return False
            tail = self.pages[-1]
            if tail.prepared.page.after != self.page_source.through:
                # Rejected preparation still leaves the source gap reachable.
                tail.prepared.page = replace(tail.prepared.page, has_newer=True)
                self._update_edges()
            if self.pages[-1].prepared.page.has_newer and self.window.follows_tail:
                await self.publish_held_latest(publication_current)
        return True

    async def source_is_current(self, snapshot) -> bool:
        return snapshot.current(self)

    def _complete_latest(
        self, snapshot: HistorySourceSnapshot, request: LatestViewportRequest,
    ) -> None:
        if snapshot.current(self):
            request.restore(snapshot.window)
            request.destination.source_settled(snapshot.window)
            snapshot.window.lookahead.destination_complete()
            # Fill the remaining off-screen runway asynchronously right after first paint.
            snapshot.window.request_preparation()

    def paging_window(self):
        # What an edge check decides from: the saved extent, the pages'
        # loaded ranges and the filter. A check that finds a read running is
        # skipped, and the read asks again only when one of these changed
        # under it, so a filter chosen during a read must count.
        return self.page_source.through, self.filter, tuple(
            (page.prepared.page.before, page.prepared.page.after, page.prepared.capture_range()) for page in self.pages)

    def rows_published(self) -> None:
        """Admit source rows and withdraw their live predecessors before yielding."""
        self._source_state.rows_published(self)
        for page in self.pages:
            page.display = True

    def source_failed(self, error) -> None:
        self.retire_source()
        self.app.show_error(error, "History")

    def prepare_viewport(self) -> None:
        """Consume committed geometry once, on this source's own pump."""
        if self.can_draw_on_screen:
            self.latest = self.latest.resume(self)
            self.prepare_visible_pages()
            self.state.check_edges(self)

    def check_visible_notifications(self) -> None:
        """Refresh visible delivery/read receipts; histories carrying notifications override."""

    def invalidate_projection(self) -> None:
        self._generation += 1

    def supersede_source_work(
        self, operation: WorkingTranscript, request: LatestViewportRequest,
    ) -> None:
        """Replace an edge read with End's destination without publishing it."""
        if self._source_state is not operation:
            return
        self._source_observation.close()
        self._source_state = operation.source
        self.cancel_work()
        request.apply(self)

    def retire_source(self, *, parked: bool = False) -> Awaitable[None]:
        """Withdraw publication now; join its cancelled work independently."""
        self._source_observation.close()
        source = self._source_state.retirement_source()
        self._source_state = (ParkedSourceTranscript(source) if parked
                              else RetiredSourceTranscript(source))
        self._generation += 1
        if self.is_attached:
            self.window.histories.discard(self)
        self._source_state.retire_preparation(self)
        return self.joined(self.cancel_work())

    def finish_source_work(self, operation: WorkingTranscript) -> None:
        # Only the current operation may publish. A cancelled
        # old operation cannot publish again or settle a newer source's work.
        if self._source_state is operation:
            self._source_observation.close()
            self._source_state = operation.source
            if self.state.can_draw:
                self.window.check_follow()
                # The admitted operation owns source and reader progress.
                # Native compensation and unchanged reads cannot rearm it.
                if operation.progressed(self):
                    self.request_preparation()
                self.latest.prepare(self)
                self.publish_core(TranscriptSourceWorkFinished())
                if all(history.state.accepts_source_work for history in self.window.histories):
                    self.window.reader_position.source_settled(self.window)
            # Work handed over while this held the source; what arrives while it runs is owed
            # to that operation in turn, so a burst's last revision is always read.
            for work in tuple(operation.owed.values()):
                self.schedule_source_work(work)

    def resume_source(self) -> None:
        self._source_state = self._source_state.resume()
        self.followed_here()
        self.source_resumed()
        self.window.check_follow()
        self.request_preparation()

    @property
    def fragments(self) -> tuple[HistoryFragment, ...]:
        return tuple(fragment for page in self.pages for fragment in page.prepared.fragments)

    @property
    def fragment_limit(self) -> int:
        # Screen rows are not fragment counts: one prepared fragment may contain
        # a dozen lines or a whole indivisible Markdown block. Grow with the
        # number actually visible, keeping two loaded batches in reserve.
        return max(self._fragment_budget, self._visible_fragment_budget())

    def _visible_fragment_budget(self) -> int:
        return self.budget.item_limit(len(self.visible_fragments()))

    @property
    def fragment_count(self) -> int:
        return sum(page.prepared.stop - page.prepared.start for page in self.pages)

    def load_initial_page(self) -> None:
        self.request_latest(LatestPosition.hold(self.window))

    def extend_source(self, through: TranscriptCursor) -> None:
        """The source now reaches `through`; the drawn pages stay as they are."""
        self._generation += 1
        self.page_source.through = through
        edge = self.pages[-1]
        edge.prepared.page = replace(edge.prepared.page, has_newer=edge.prepared.page.after != through)
        self._update_edges()

    @property
    def selected_categories(self) -> frozenset[type[MessageCategory]]:
        """A saved viewer or nested pager shows every category; a conversation's history shows its filter."""
        return all_categories()

    # How a restricted category selection shows: Textual reads and mounts a projection
    # (`SeekingFilter`), Qt draws only the selected rows of the pages it holds (`DrawnFilter`).
    # Each frontend's history names its `toad.transcript_filter.FilterState` member.
    restricted_filter: ClassVar[type]

    @property
    def drawn_extent(self) -> tuple[int, int]:
        """The rows the loaded pages draw and the messages behind them, each page measured once."""
        drawn = tuple((rows, page) for page in self.pages if (rows := page.line_count))
        return (sum(rows for rows, _page in drawn),
                sum(page.prepared.stop - page.prepared.start for _rows, page in drawn))

    @property
    def undrawn(self) -> bool:
        """Nothing of the bound source has been drawn yet."""
        return not self.draws_rows

    @property
    def draws_rows(self) -> bool:
        """Whether the loaded range draws anything: the first page that does answers, with no sum
        over the rest. Asked on every scrolled frame, so its cost must not grow with history."""
        return any(page.line_count for page in self.pages)

    @property
    def drawn_tail_followed(self) -> bool:
        return not self.drawn_end_more and self.follows_source_tail

    async def _load_page(
        self, end: PageEnd,
        publication_current: Callable[[], bool] = lambda: True,
    ) -> bool:
        """Publish one readable range; report whether its edge still needs rows."""
        snapshot = self.source_snapshot()
        window = self.window
        # Only an append beyond the fully drawn, followed end is an arrival.
        # Local range growth, older paging and destination restoration are not.
        followed_end = end.fresh(self)

        def current() -> bool:
            if not snapshot.current(self) or not publication_current():
                return False
            return window.follows_tail if followed_end else window.lookahead.demand.accepts_result(end)

        try:
            if not current():
                return False
            edge = end.edge(self.pages)
            page_range = edge.prepared.capture_range()
            edge_cursor = edge.prepared.page.before, edge.prepared.page.after
            demand = window.lookahead.demand
            missing = (window.lookahead.ahead_rows(window.viewport_rows) if followed_end
                       else window.lookahead.read_rows(self, end))
            local = end.can_extend(edge.prepared)
            if local:
                staged = edge.prepared.for_view()
            else:
                source = self.page_source
                if not source.has_more(end, edge.prepared.page):
                    return False
                staged = await source.get(end.adjacent(edge.prepared.page))
                demand.source_read()
                if (not await self.source_is_current(snapshot) or not current()
                        or not await source.accept_page(self, edge, staged)):
                    return False
            edge_chunk = (
                max(1, missing)
                if followed_end
                else window.runway(self).edge_chunk_rows(demand, end, window.viewport_rows, missing)
            )
            await staged.prepare_rows(
                self, current, target=self, selected=self.selected_categories, end=end,
                boundary=end.edge_boundary(edge, local, staged),
                rows_needed=edge_chunk,
                limit=self.fragment_limit)
            if not current():
                return False
            async with window.history_lock:
                if not current():
                    return False
                if end.edge(self.pages) is not edge:
                    return False
                if edge.prepared.capture_range() != page_range:
                    return False
                protected = {fragment.key for fragment in self.visible_fragments()}
                async with window.preserve_history():
                    arrivals = self._source_state.arriving(staged, followed_end)
                    await self._extend_and_trim(edge, end, local, protected, staged, current=current)
                    self._require_can_draw()
                    self._publish_arrivals(arrivals)
                    self.rows_published()
                    if not local:
                        await self._page_added(staged.page, staged.fragments)
            # Launch speculative next-page prefetch AFTER the foreground edge has mounted,
            # so background pre-rendering never saturates the 2-worker pool ahead of visible rows.
            window.lookahead.demand.prepare_ahead(window.lookahead, self, staged.page, end)
            self.state.delivered(self)
            advanced = end.edge(self.pages)
            if (advanced is edge and edge.prepared.capture_range() == page_range
                    and (edge.prepared.page.before, edge.prepared.page.after) == edge_cursor):
                return False
            if followed_end or not current():
                return False
            return bool(window.lookahead.read_rows(self, end))
        except _DrawingStopped:
            return False
        finally:
            if self.state.can_draw:
                self.window.check_follow()

    async def show_from_head(self, head: HistoryFragment, show: Callable[[], None]) -> None:
        """Apply `show`, which leaves a message drawing only its head, where that head lies above
        the drawn range. The rows that then fill the window are prepared first, while the message
        still shows whole, and drawn in the call that applies it: the window was empty from the
        collapse until they were prepared."""
        snapshot = self.source_snapshot()
        window = self.window
        page = next((page for page in self.pages if head in page.prepared.fragments), None)
        if page is None:
            return show()
        drawn = page.prepared.fragment_range

        def current() -> bool:
            return (snapshot.current(self) and page in self.pages
                    and page.prepared.fragment_range == drawn)

        staged = page.prepared.for_view()
        boundary = staged.fragments.index(head)
        staged.set_fragment_range(slice(boundary, boundary))
        try:
            await staged.prepare_rows(
                self, current, target=self, selected=self.selected_categories, end=OLDER_END,
                boundary=boundary, rows_needed=max(1, window.viewport_rows), limit=self.fragment_limit)
            await window.history_lock.acquire()
        except BaseException:
            # The reader's choice holds whatever became of the rows prepared for it.
            show()
            raise
        try:
            show()
            if not current():
                return
            staged.set_fragment_range(slice(staged.start, boundary + 1))
            protected = {fragment.key for fragment in self.visible_fragments()}
            await self._extend_and_trim(page, OLDER_END, True, protected, staged, current=current)
            self.rows_published()
        except _DrawingStopped:
            return
        finally:
            window.history_lock.release()

    async def _extend_and_trim(
        self, edge: DrawnPage, end: PageEnd, local: bool,
        protected: set[FragmentKey], prepared: PreparedTranscriptPage, *,
        current: Callable[[], bool],
    ) -> None:
        """Load the next range and trim fragments the reader is not seeing.

        protected holds ids of fragments that must stay loaded: the visible
        ones and those just loaded for the reader's direction of travel.
        """
        async with self.lock:
            previous_start = self.pages[0], self.pages[0].prepared.start
            overlay_visible = bool(self.filter.overlay.visible_fragments())
            protected_pages: set[DrawnPage] = set()
            if not prepared.fragments:
                # A nonmatching interval advances the original source span,
                # not the native tree. No empty page widget or decoded cache.
                end.advance_empty(edge.prepared, prepared)
            elif local:
                previous = {fragment.key for fragment in edge.prepared.fragments_in_range}
                if not await edge.prepared.extend(edge, prepared, current):
                    raise _DrawingStopped
                self._require_can_draw()
                protected.update(fragment.key for fragment in edge.prepared.fragments_in_range
                                 if fragment.key not in previous)
            else:
                page_range = edge.prepared.capture_range()
                async with self.page_view_type.acquire(
                    self, prepared, end=end, pages=self.pages,
                    current=lambda: current() and edge.prepared.capture_range() == page_range,
                ) as view:
                    end.append(self.pages, view)
                protected.update(fragment.key for fragment in view.prepared.fragments_in_range)
                protected_pages.add(view)
            self._fragment_budget = limit = self.budget.item_limit(len(protected))
            total_fragments = self.fragment_count
            excess = total_fragments - limit
            while (excess > 0 or len(self.pages) > limit) and (total_fragments > 1 or len(self.pages) > 1):
                for side in end.eviction_order(self):
                    # A visible older projection protects the range between it
                    # and the main pages, just like a visible page.
                    if not side.can_evict(overlay_visible):
                        continue
                    evicted = side.edge(self.pages)
                    if evicted in protected_pages:
                        continue
                    members = tuple(side.eviction_fragments(evicted.prepared))
                    available = 0
                    for fragment in members:
                        if fragment.key in protected:
                            break
                        available += 1
                    if available or not members:
                        break
                else:
                    # No side has a page it may evict.
                    break
                count = evicted.prepared.stop - evicted.prepared.start
                remove_count = min(max(0, excess), available, total_fragments - 1)
                if remove_count >= count and len(self.pages) > 1:
                    side.pop(self.pages)
                    evicted.remove()
                    excess -= count
                    total_fragments -= count
                else:
                    if not remove_count:
                        break
                    trimmed = min(remove_count, count)
                    side.trim(evicted, trimmed)
                    excess -= trimmed
                    total_fragments -= trimmed
            self.filter.canonical_moved(previous_start, overlay_visible)
            self._update_edges()


class ConversationPager(HistoryPager):
    """A conversation's pager: it can replace its whole source with a newer reading of it."""

    view: object
    """The conversation this pager draws, whose composer's submissions it settles."""

    @property
    def selected_categories(self) -> frozenset[type[MessageCategory]]:
        return self.view.visible_categories

    def window_shown(self) -> None:
        """The window moved or laid out: a sent message it now shows retires from the delivery
        preview on this frame. The view settles after reading a change, but a following window
        scrolls to the new row one layout later, and nothing settled then."""
        self.view.submissions.settle()

    async def show_newest(self, request: ReplacementViewportRequest, *,
                          arrivals: tuple[HistoryFragment, ...] = (),
                          publication_current: Callable[[], bool] = lambda: True) -> bool:
        """Replace the drawn source through the same in-`preserve_history()` arrival path
        used by incremental appends, retaining the followed tail's active arrivals."""
        previous_keys, retained = self._capture_arrival_context(
            animates=request.animates_arrivals,
            has_explicit_arrivals=bool(arrivals),
        )
        self._generation += 1
        return await self.jump_latest(
            request,
            publication_current,
            arrivals=arrivals,
            continuing=retained,
            previous_keys=previous_keys,
        )


class NativePager:
    """What the toolkit's own history base answers for the pager: listed after that base,
    so its members answer first. Textual's Widget and CoreEventReceiver supply these."""

    lock: asyncio.Lock

    @abstractmethod
    def repaint(self, fragments: tuple[HistoryFragment, ...] = (), *, continuing=()) -> None:
        """Draw these fragments' rows again (Textual's history animates them in)."""

    @property
    @abstractmethod
    def is_attached(self) -> bool: ...

    @property
    @abstractmethod
    def is_leaving(self) -> bool:
        """Whether the history is being taken down: its source states stop drawing."""

    @abstractmethod
    def run_worker(self, work: Callable[[], Awaitable[object]], **options: object) -> object:
        """Run source work off the caller; the handle's wait() joins it."""

    @abstractmethod
    def call_after_refresh(self, callback: Callable, *arguments: object) -> object:
        """Call back once the next frame is drawn."""

    @abstractmethod
    async def remove_children(self, pages: tuple[DrawnPage, ...]) -> None:
        """Retire page views the pager no longer draws."""

    @abstractmethod
    def publish_core(self, event: object) -> None:
        """Tell the history's listeners its source work finished."""


class DrawsBusMessages:
    """The fragments the loaded pages draw, and whether the window shows a bus message."""

    pages: deque[DrawnPage]

    @property
    def fragments_in_range(self) -> tuple[HistoryFragment, ...]:
        return tuple(fragment for page in self.pages for fragment in page.prepared.fragments_in_range)

    def draws(self, reference: MessageReference) -> bool:
        """Whether the window shows the bus message `reference` names: its first row is laid
        out and starts above the window's bottom edge. A message only paged into range, or laid
        out below the edge in the frame before a following window scrolls to it, is not shown
        yet, so the delivery preview keeps it for that frame (it went for one frame before the
        message came into view). `message_top` and `viewport_rows` are the window's unit."""
        window = self.window
        for fragment in reversed(self.fragments_in_range):
            if fragment.draws(reference):
                top = window.message_top(fragment.key)
                return top is not None and top < window.scroll_y + window.viewport_rows
        return False
