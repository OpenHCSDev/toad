"""Category-filtered transcript page projections and off-loop filter work."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, replace

from agent_comms.ui_model.message_category import MessageCategory
from toad.client.fragments import HistoryFragment
from toad.client.history_preparation import PageRequest
from toad.client.prepared_page import (
    HeldProjection,
    PageFragmentRange,
    PreparedTranscriptPage,
)
from toad.client.prepared_pages import ClosedHistory, PreparedPageSource
from toad.work_preparation import (
    PreparationRuntime,
    PreparationStorage,
    PreparationWork,
    PreparedResult,
    UniqueRevision,
    WorkKey,
    WorkLane,
)


@dataclass(frozen=True)
class FilteredTranscriptBatch:
    prepared: PreparedTranscriptPage
    stop: int


@dataclass(frozen=True)
class TranscriptFilterWork(PreparationStorage[FilteredTranscriptBatch], PreparationWork[FilteredTranscriptBatch]):
    """Select the next bounded presentation batch off-loop from source data."""

    lane = WorkLane.MODEL

    page: PreparedTranscriptPage
    fragments: tuple[HistoryFragment, ...]
    selected: frozenset[type[MessageCategory]]
    stop: int
    limit: int

    async def identity(self, runtime: PreparationRuntime) -> WorkKey:
        # This is a cursor operation, not a kept copy of the source history.
        return WorkKey(type(self), UniqueRevision())

    async def execute(
        self, runtime: PreparationRuntime, key: WorkKey,
    ) -> PreparedResult[FilteredTranscriptBatch]:
        return await runtime.run_thread(lambda: self.finish_result(key, self.prepare()))

    def result_size(self, result: FilteredTranscriptBatch) -> int:
        return 64 + result.prepared.retained_bytes

    def prepare(self) -> FilteredTranscriptBatch:
        matches = []
        stop = self.stop
        if not self.selected:
            return FilteredTranscriptBatch(self.page.project(()), 0)
        while stop and len(matches) < self.limit:
            stop -= 1
            fragment = self.fragments[stop]
            if fragment.shown_in(self.selected):
                matches.append(fragment)
        return FilteredTranscriptBatch(self.page.project(tuple(reversed(matches))), stop)


class TranscriptPageProjection(ABC):
    @abstractmethod
    async def project(self, page: PreparedTranscriptPage, runtime: PreparationRuntime) -> PreparedTranscriptPage:
        pass


@dataclass(frozen=True)
class RangeCategoryProjection(TranscriptPageProjection):
    selected: frozenset[type[MessageCategory]]
    boundary: PageFragmentRange

    def fragments_for(self, page: PreparedTranscriptPage):
        if self.boundary.page() is page:
            return self.boundary.members
        return page.fragments

    async def project(self, page: PreparedTranscriptPage, runtime: PreparationRuntime) -> PreparedTranscriptPage:
        # Filter one source page on the model lane. The same bounded pager
        # used for unfiltered history decides which widgets to show.
        fragments = self.fragments_for(page)
        matches = await runtime.submit(TranscriptFilterWork(
            page, fragments, self.selected, len(fragments), len(fragments),
        ))
        return matches.prepared


class ProjectedTranscriptSource(PreparedPageSource, HeldProjection):
    """A projected prefix with a fixed boundary and ordinary bidirectional reads.

    The boundary is the unread prefix of one main page. Earlier reads
    stop at its native before cursor; reaching that cursor forwards returns the
    kept boundary rather than overlapping the main mounted tail.
    Only the boundary and the caller's bounded pages remain strongly kept.
    """

    def measure_projection(self) -> None:
        self.measure_held(self.held_pages, self.projection_source)

    def __init__(
        self, boundary: PreparedTranscriptPage, source: PreparedPageSource,
        projection: TranscriptPageProjection,
    ) -> None:
        super().__init__()
        self.runtime, self.projection = source.runtime, projection
        self.through = boundary.page.after
        self._raw = source.prefix(boundary.page.before)
        self.scope = self._raw.scope
        self._boundary = boundary
        self._projected_boundary: PreparedTranscriptPage | None = None

    async def boundary(self) -> PreparedTranscriptPage:
        if self._projected_boundary is None:
            projected = await self.projection.project(self._boundary, self.runtime)
            self._projected_boundary = replace(projected, page=replace(
                projected.page, has_newer=False,
                has_older=self._raw.has_older(projected.page),
            ))
        return self._projected_boundary

    def prefix(self, through) -> PreparedPageSource:
        return self._raw.prefix(through)

    def _at_boundary(self, request: PageRequest) -> bool:
        boundary = request.end.edge((self.through, self._boundary.page.before))
        return self._raw.edge_reached(request, boundary)

    async def _get(self, request: PageRequest) -> PreparedTranscriptPage:
        if self._at_boundary(request):
            return await self.boundary()
        initial = await self._raw.get(request)
        prepared = await self.projection.project(initial, self.runtime)
        return await request.end.project(self, initial, prepared)

    async def _prepare(self, request: PageRequest) -> None:
        if self._at_boundary(request):
            await self.boundary()
        else:
            await self._raw.prepare(request)

    def _close_reader(self) -> None:
        self._raw.close()
        self._raw = ClosedHistory(self.through, self.runtime)
        self._projected_boundary = None
