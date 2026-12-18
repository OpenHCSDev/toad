"""Bounded, cursor-paged saved history; all transcript interpretation is model-owned."""

from __future__ import annotations

from abc import ABC, abstractmethod
from bisect import bisect_right
from collections import deque
from collections.abc import Awaitable, Callable, Iterable, Iterator
from contextvars import Context
from dataclasses import dataclass, field, replace
from functools import cached_property, partial
from itertools import accumulate, chain
from typing import Final
from weakref import ref

from agent_comms.nominal.fold import Absorbs, Accumulates, Fold
from agent_comms.team.team_hud import TeamBoardCut
from agent_comms.transcript.transcript_events import TranscriptEvent
from agent_comms.transcript.transcript_wire import TranscriptPage
from agent_comms.ui_model.message_category import (
    MessageCategory,
    all_categories,
)
from agent_comms.ui_model.surface_providers.run_output import RunOutputProvider
from agent_comms.ui_model.surface_providers.team_board import TeamBoardProvider
from agent_comms.ui_model.team_board_surface import TeamBoardCutSurface
from live_surfaces.subscriptions import SurfaceReaderScope
from live_surfaces.surface import TextSurface
from metaclass_registry.mro_dispatch import handles
from rich.segment import Segment
from rich.style import Style, Style as RichStyle
from textual import on
from textual._compositor import IntrinsicSubtreeGeometry
from textual._measurement import INDEPENDENT_HEIGHT, height_dependency
from textual._paint_state import PaintState
from textual.app import ComposeResult
from textual.await_complete import AwaitComplete
from textual.containers import VerticalGroup
from textual.events import Mount, MouseScrollDown, MouseScrollUp, Unmount
from textual.geometry import Region, Size
from textual.message import Message
from textual.strip import Strip
from textual.widget import Widget
from textual.worker import Worker, WorkerCancelled

from toad.block_navigation import ConversationEntry, FragmentBlockCursor
from toad.client.fragment_parts import FragmentKey, Shown
from toad.client.history_coverage import ReportsCoveredPages
from toad.client.committed_history import CommittedHistoryBase
from toad.client.history_pager import ConversationPager, HistoryPager, NativePager
from toad.client.message_surfaces import (
    MessageRunOutputReader,
    MessageSurfaceReader,
    MessageTeamBoardReader,
)
from toad.client.prepared_page import (
    HeldProjection,
    PageFragmentRange,
    PreparedTranscriptPage,
    UnreadTranscriptPage,
)
from toad.client.presentation_budget import PresentationBudget
from toad.client.view_settings import ViewSettingsOwner
from toad.core.projection import MroProjection
from toad.message_rows import RecordedMessageClock
from toad.native_style import SecondaryText
from toad.no_worker import NoWorker
from toad.session_scope import SessionScope
from toad.settings_scope import SettingsReader
from toad.transcript_filter import Filtered, FilterState, ProjectionOwner, SeekingFilter
from toad.transcript_preparation import SavedTranscript
from toad.client.prepared_pages import (
    ClosedHistory,
    PreparedPageSource,
    ReplaceablePageSource,
)
from toad.client.history_state import (
    LiveTranscript,
    ParkedSourceTranscript,
    RetiredSourceTranscript,
    TranscriptState,
)
from toad.widget_actions import Activates
from toad.widgets.history_anchor import HistoryWindow
from toad.client.reader_position import (
    FragmentLocation,
    FragmentPosition,
    ReaderPage,
    UnloadedFragment,
)
from toad.widgets.linked_rows import (
    AutoReferenceRendering,
    HorizontalRows,
    OpensLinks,
    selection_painted,
)
from toad.client.history_notifications import HistoryNotifications, SourceNotifications
from toad.client.history_preparation import (
    NEWER_END,
    OLDER_END,
    HistorySourceSnapshot,
    PageRequest,
)
from toad.widgets.presentation_window import UNPLACED, PointerRows, Unplaced, arranged
from toad.widgets.rich_line_renderer import (
    BlockSpan,
    Lines,
    PreparedLines,
    Row,
)
from toad.widgets.selection import ClickableMutedStatic, HoverSelection
from toad.widgets.transcript_fragments import (
    TEXTUAL_FRAGMENT_CLASSES,
    TranscriptFragment,
)
from toad.client.fragments import HistoryFragment
from toad.client.subscribers import CallbackSubscription, CoreObserverDispatch
from toad.client.view_layout import SurfaceViewFollower
from toad.core_event_carrier import CoreEventMessage, CoreEventReceiver
from toad.link_opening import TogglesFragmentShown
from toad.widgets.transcript_lines import (
    BlockLines,
    LinePreparation,
    LineTarget,
    RowAcquisition,
    TranscriptLinesBatchRenderTask,
)
from toad.work_preparation import (
    PreparationRuntime,
    PreparationStorage,
    PreparationWork,
    PreparedResult,
    UniqueRevision,
    WorkKey,
    WorkLane,
)


class SurfaceRowsHost(SettingsReader):
    """The native page supplies its configuration, publication pump and row updates."""

    is_attached: bool
    is_leaving: bool

    def schedule_surface_publication(self, receiver: CoreObserverDispatch,
                                     publication: CoreEventMessage) -> bool:
        raise NotImplementedError

    def surface_rows_changed(self, binding: TuiSurfaceRows, block: int) -> None:
        raise NotImplementedError


class TuiSurfaceObject(MessageSurfaceReader):
    """One non-widget reader; only its bounded visible rows become new snapshots."""

    def __init__(self, binding: TuiSurfaceRows, surface: TextSurface, block: int,
                 *, scope: ViewSettingsOwner) -> None:
        self.binding, self.surface, self.block = binding, surface, block
        self._row_cache: dict[tuple, Row] = {}
        super().__init__(scope=scope)

    @property
    def is_attached(self) -> bool:
        return self.binding.host.is_attached

    @property
    def is_leaving(self) -> bool:
        return self.binding.host.is_leaving

    def repaint_all(self) -> None:
        self.binding.host.surface_rows_changed(self.binding, self.block)

    def repaint_rows(self, start: int, stop: int) -> None:
        if start < self.first_row + self.visible_rows and stop > self.first_row:
            self.repaint_all()

    def snapshot(self) -> PreparedLines:
        width, console = self.binding.source.width, self.binding.source.renderer.console
        rows, cache = [], {}
        for index in range(self.first_row, self.first_row + self.visible_rows):
            row = self.surface.row(index)
            key = (index, row.line_number, row.line_updates, row.fold_updates,
                   row.offset, row.cursor_column, row.padding_style, width)
            held = self._row_cache.get(key)
            if held is None:
                held = tuple(Segment.adjust_line_length(
                    list(row.content.render(console)), width, style=row.padding_style, pad=True,
                ))
                if row.cursor_column is not None and 0 <= row.cursor_column < width:
                    before, cursor, after = Segment.divide(
                        held, (row.cursor_column, row.cursor_column + 1, width),
                    )
                    held = (*before, *Segment.apply_style(cursor, Style(reverse=True)), *after)
            cache[key] = held
            rows.append(held)
        self._row_cache = cache
        return PreparedLines(width, tuple(rows))

    def retire(self) -> None:
        self._row_cache.clear()


class TuiRunOutputObject(MessageRunOutputReader, TuiSurfaceObject):
    """The shared output reader painted by a page instead of a document."""


class TuiTeamBoardObject(
    MessageTeamBoardReader,
    TuiSurfaceObject,
):
    """The shared board reader delivered through the owning native page."""

    binding: TuiSurfaceRows

    def post_core_event(self, event, subscription) -> bool:
        return self.binding.host.schedule_surface_publication(
            self, CoreEventMessage(event, subscription),
        )

    def post_core_callback(self, event, subscription: CallbackSubscription) -> bool:
        return self.binding.host.schedule_surface_publication(
            self, CoreEventMessage(event, subscription, subscription.consume),
        )


class BoundMessageRows(BlockLines):
    """The page replaces equal-height child snapshots without rebuilding static strips."""

    prepared_blocks: list[PreparedLines]

    def __init__(self, binding: TuiSurfaceRows) -> None:
        source = binding.source
        super().__init__(source.width, source.preparation, source.renderer)
        self.binding = binding
        self.prepared_blocks = list(source.prepared_blocks)
        for block in binding.readers:
            self.prepared_blocks[block] = binding.snapshot(block)

    @property
    def content_width(self) -> int:
        return max(self.width, self.binding.source.content_width)

    def update_surface_block(self, binding: TuiSurfaceRows, block: int) -> bool:
        """Different geometry waits for layout; equal geometry repaints its existing box."""
        if binding is not self.binding:
            return False
        snapshot = self.binding.snapshot(block)
        if snapshot.height != self.prepared_blocks[block].height:
            return False
        self.prepared_blocks[block] = snapshot
        return True


class TuiSurfaceRows(SurfaceReaderScope[TuiSurfaceObject], MroProjection[TuiSurfaceObject]):
    """A measured message owns its readers; the fragment retains only immutable source."""

    def __init__(self, host: SurfaceRowsHost, key: FragmentKey, source: BlockLines) -> None:
        self.host, self.key, self.source = host, key, source
        self.readers = {
            index: tuple(self.project_value(provider, index) for provider in providers)
            for index, providers in source.preparation.surface_slots
        }

    @handles(RunOutputProvider)
    def run_output(self, provider: RunOutputProvider, block: int) -> TuiSurfaceObject:
        scope = self.host.configuration_scope
        surface = provider.open(scope.app.project_dir, width=self.source.width,
                                padding_style=Style.null())
        return TuiRunOutputObject(self, surface, block, scope=scope, provider=provider)

    @handles(TeamBoardProvider)
    def team_board(self, provider: TeamBoardProvider, block: int) -> TuiSurfaceObject:
        surface = TeamBoardCutSurface(TeamBoardCut(), width=self.source.width,
                                      padding_style=Style.null())
        reader = TuiTeamBoardObject(self, surface, block, scope=self.host.configuration_scope,
                                   provider=provider)
        surface.subscribe(reader)
        self.track_surface_reader(surface, reader)
        return reader

    def snapshot(self, block: int) -> PreparedLines:
        return PreparedLines(
            self.source.width,
            tuple(row for reader in self.readers[block] for row in reader.snapshot()),
        )

    def matches(self, source: BlockLines) -> bool:
        return (self.source.width == source.width
                and self.source.preparation.surface_slots == source.preparation.surface_slots)

    def wrap(self, source: BlockLines) -> BoundMessageRows:
        self.source = source
        return BoundMessageRows(self)

    def close(self) -> None:
        for readers in self.readers.values():
            for reader in readers:
                reader.retire()
        self.release_surface_readers()
        self.readers.clear()

    def scroll(self, block: int, delta: float) -> bool:
        return any(reader.scroll_rows(delta) for reader in self.readers.get(block, ()))




@dataclass(frozen=True)
class FragmentSpan(BlockSpan, FragmentLocation):
    """A block span placed in its page, carrying the message it belongs to."""

    fragment: TranscriptFragment = field(kw_only=True)
    page: object = field(kw_only=True)

    @classmethod
    def in_page(cls, page, fragment: TranscriptFragment,
                first: int, span: BlockSpan) -> FragmentSpan:
        return cls(index=span.index, first=first + span.first, height=span.height,
                   drawn=span.drawn, fragment=fragment, page=page)

    def tooltip(self) -> str | None:
        return RecordedMessageClock(self.fragment.timestamp).display()[1]

    def selected_by(self, cursor: FragmentBlockCursor) -> bool:
        cursor.fragment = self.fragment
        return True

    def bodies(self) -> tuple[Widget, ...]:
        return (self.page,)

    def laid_out(self, window: HistoryWindow) -> bool:
        return self.page.rows_measured and any(window.placements(self.bodies()))

    def destination(self, window: HistoryWindow, fraction: float, captured_height: int = 0) -> float:
        # A hidden child lands on the next drawn sibling, otherwise the previous.
        return window.row_of(self.page) + self.first + (fraction * self.height if self.drawn else 0)


class RowChange(Fold):
    """What new lines ask of the page that draws them: repaint rows in their measured box, or
    measure the page again. A page folds the changes of every fragment that changed."""

    @abstractmethod
    def apply(self, page) -> None: ...


@dataclass(frozen=True)
class RepaintRows(Accumulates, RowChange):
    rows: tuple[tuple[LaidOutRow, BlockLines], ...] = ()

    def including(self, repaint: RepaintRows) -> RepaintRows:
        return RepaintRows(self.rows + repaint.rows)

    def apply(self, page) -> None:
        for row, lines in self.rows:
            page.repaint_row(row.slot, lines)
        if self.rows:
            # No layout follows a same-height repaint. Publish the replaced rows
            # to the viewport too, so a pinned header follows its source.
            page.history.window.prepare_viewport()


class MeasureAgain(Absorbs, RowChange):
    """One fragment whose rows cannot keep their box sends the whole page to layout."""

    def apply(self, page) -> None:
        page.range_changed()


class UndrawnFragment:
    """No loaded page draws this fragment: it has no rows and the screen shows none."""

    rows = range(0)

    def first_drawn(self, rest: UndrawnFragment) -> UndrawnFragment:
        """Return the first drawn placement between this placement and ``rest``."""
        return rest

    def has_drawn_rows(self) -> bool:
        return False

    def reveal_head(self, window: HistoryWindow, head_key: object) -> bool:
        """Glide the head row into view when already drawn; an undrawn fragment has no row."""
        return False

    @property
    def placement(self) -> Unplaced:
        """Where the screen shows the page drawing the fragment."""
        return UNPLACED

    def shown(self) -> Unplaced:
        return self.placement.shown_rows(self.rows)

    def head_on_screen(self, window: HistoryWindow) -> bool:
        """Whether the fragment's first row is drawn at or below the viewport's top."""
        return self.placement.shows_from(self.rows.start, window.scrollable_content_region.y)

    def head_hidden(self, window: HistoryWindow, height: int) -> bool:
        """Whether a message of this height starting here needs its head placed."""
        return self.placement.head_hidden(self.rows.start, window, height)

    def show(self, history) -> None:
        """Scroll just far enough that the fragment's rows are on screen; an undrawn one has none."""


UNDRAWN = UndrawnFragment()


@dataclass(frozen=True)
class DrawnFragment(UndrawnFragment):
    """The page that draws a fragment and its rows there."""

    page: object
    rows: range

    def first_drawn(self, rest: UndrawnFragment) -> UndrawnFragment:
        return self

    def has_drawn_rows(self) -> bool:
        return True

    def reveal_head(self, window: HistoryWindow, head_key: object) -> bool:
        return window.animation_clock.enabled and self.page.fragment_row(head_key, 0).reveal_above(window)

    @property
    def placement(self) -> Unplaced:
        return self.page.placement

    def show(self, history) -> None:
        """Layout places only the pages near the screen. Pages follow one another
        without a gap, so the first placed page gives the window rows of every other."""
        pages = history.pages
        starts = dict(zip(pages, accumulate((p.line_count for p in pages), initial=0)))
        for placed_page, placed in history.window.placements(pages):
            shift = starts[self.page] + placed - starts[placed_page]
            history.window.show_rows(range(self.rows.start + shift, self.rows.stop + shift))
            return


class LaidOut(ABC):
    """A fragment's rows in its page's measured layout, or their absence."""

    def measured_again(self) -> RowChange:
        return MeasureAgain()

    @abstractmethod
    def replaced_by(self, lines: BlockLines) -> RowChange: ...

    @abstractmethod
    def placement(self, page) -> UndrawnFragment: ...

    @abstractmethod
    def placed(self, candidate: TranscriptFragment, key: FragmentKey, block: int) -> FragmentLocation: ...


class NotLaidOut(LaidOut):
    """A fragment the last layout drew no rows for."""

    def replaced_by(self, lines: BlockLines) -> RowChange:
        return self.measured_again()

    def placement(self, page) -> UndrawnFragment:
        return UNDRAWN

    def placed(self, candidate: TranscriptFragment, key: FragmentKey, block: int) -> FragmentLocation:
        return UnloadedFragment()


NOT_LAID_OUT = NotLaidOut()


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


@dataclass(frozen=True)
class RangeCategoryProjection:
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
        projection: RangeCategoryProjection,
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


class TranscriptSourcePreparation(HistoryPager, CoreEventReceiver):
    """Shared source preparation; native widget and operational session stay separate."""

    @property
    def window(self) -> HistoryWindow:
        return self.query_ancestor(HistoryWindow)


    @property
    def can_draw_on_screen(self) -> bool:
        if not self.state.can_draw:
            return False
        return self.screen.is_current

    def source_snapshot(self) -> HistorySourceSnapshot:
        return HistorySourceSnapshot(self._generation, self.window, self.screen,
                                     self.source_identity)

    @on(Unmount)
    async def on_unmount(self) -> None:
        self._source_observation.close()
        # Parked preparation belongs to the logical document. Unmount revokes
        # this publisher, not the source scope transferred with it.
        self._source_state.retire_preparation(self)
        self._source_state = RetiredSourceTranscript(self._source_state.retirement_source())
        self._generation += 1
        self.window.histories.discard(self)
        await self.close_source_reader()

    def request_preparation(self) -> None:
        """Use the frame's preparation slot for this independent source.

        The window supplies scroll/layout demand. A pager keeps its own native
        callback scope so a held sibling cannot block its source publication.
        The frame owns deduplication, including work requested during I/O.
        """
        if self.can_draw_on_screen:
            self.screen.frame_presentation.defer(self, self.prepare_viewport)


    def prepare_visible_pages(self) -> None:
        for page in self.visible_pages():
            page.prepare_viewport(self.window)

    def cancel_work(self) -> list:
        return self.workers.cancel_node(self)

    def joined(self, workers: list) -> AwaitComplete:
        async def join():
            for worker in workers:
                try:
                    await worker.wait()
                except WorkerCancelled:
                    pass

        # The join owns only the cancelled Worker handles, not the caller's
        # worker or message pump. AwaitComplete eagerly schedules its coroutine;
        # inheriting a failed pager's active_worker makes Worker.wait reject this
        # independent join as a self-wait.
        return Context().run(AwaitComplete, join())


class HistoryEdge(Activates, ClickableMutedStatic, can_focus=True):
    class Requested(Message):
        pass

    def activate(self) -> None:
        self.post_message(self.Requested())

class JumpToLatest(SecondaryText, HoverSelection, HistoryEdge):
    highlighted_text_style = RichStyle(bold=True)

    class Requested(Message):
        pass

async def settled[Value](value: Value) -> Value:
    """An awaitable already holding its value, for a branch that has nothing to wait on."""
    return value


@dataclass(frozen=True, eq=False)
class LaidOutRow(LaidOut):
    """One fragment's measured rows; the page's layout holds them, this reads them."""

    page: TranscriptPageView
    slot: int

    @property
    def first(self) -> int:
        return self.page._layout[self.slot][1]

    @property
    def lines(self) -> BlockLines:
        return self.page._layout[self.slot][2]

    def replaced_by(self, lines: BlockLines) -> RowChange:
        """Lines filling the same box repaint in place, so no other message shows through it;
        lines of another height need layout."""
        fragment = self.page._layout[self.slot][0]
        lines = self.page.bind_surface_rows(fragment, lines)
        return RepaintRows(((self, lines),)) if lines.height == self.lines.height else MeasureAgain()

    def placement(self, page: TranscriptPageView) -> UndrawnFragment:
        return DrawnFragment(page, range(self.first, self.first + self.lines.height))

    def _place_candidate(
        self, candidate: TranscriptFragment, same: bool, block: int, span: BlockSpan
    ) -> FragmentLocation:
        return replace(FragmentSpan.in_page(self.page, candidate, self.first, span),
                       drawn=same and span.index == block)

    def placed(self, candidate: TranscriptFragment, key: FragmentKey, block: int) -> FragmentLocation:
        same = candidate.key == key
        wanted = block if same else 0
        # No drawn child at or after the wanted one: the candidate places nothing.
        if (span := self.lines.block_span(lambda span: span.drawn and span.index >= wanted)) is None:
            return UnloadedFragment()
        return self._place_candidate(candidate, same, block, span)


class TranscriptPageView(
    AutoReferenceRendering,
    PointerRows[FragmentLocation],
    TogglesFragmentShown,
    HorizontalRows,
    ReaderPage,
    SurfaceRowsHost,
    SurfaceViewFollower,
):
    """One transcript page, drawn as its loaded fragments' prepared lines.

    Fragments never become widgets. Styled rows come from the render worker
    processes. A page styles a range's unstyled fragments before measuring it; after a status
    change a fragment draws its previous styled rows until its new ones arrive.
    The history marks arriving fragments; only their rows rise out of the background.
    """

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.overflow_x = "auto"
        self.styles.overflow_y = "hidden"

    def __init__(self, prepared: PreparedTranscriptPage, *,
                 batch_size: int = PresentationBudget.batch_items) -> None:
        self.prepared: Final[PreparedTranscriptPage] = prepared
        self.visible_categories = all_categories()
        self.prepared.configure(batch_size=batch_size)
        # Styling a range's never-styled fragments before the page measures them.
        self._style_worker: Worker[None] | NoWorker = NoWorker()
        # The rows this page draws are the rows layout last measured: each
        # drawn fragment, its first row and its lines at the measured width.
        # A changed range draws nothing new until layout has given it a box.
        self._width = 0
        self._layout: list[tuple[TranscriptFragment, int, BlockLines]] = []
        self._starts: list[int] = []
        self._fragment_slots: dict[FragmentKey, LaidOutRow] = {}
        self._surface_rows: dict[FragmentKey, TuiSurfaceRows] = {}
        self._height = 0
        self._measured = False
        super().__init__()

    def apply_surface_preferences(self) -> None:
        self.range_changed()

    def schedule_surface_publication(self, receiver: CoreObserverDispatch,
                                     publication: CoreEventMessage) -> bool:
        self.call_next(receiver.consume_publication, publication)
        return True

    def bind_surface_rows(self, fragment: TranscriptFragment, lines: BlockLines) -> BlockLines:
        if lines.unstyled(fragment):
            return lines
        binding = self._surface_rows.get(fragment.key)
        if not fragment.surfaces:
            if binding is not None:
                self._surface_rows.pop(fragment.key).close()
            return lines
        if binding is not None and not binding.matches(lines):
            self._surface_rows.pop(fragment.key).close()
            binding = None
        if binding is None:
            binding = self._surface_rows[fragment.key] = TuiSurfaceRows(self, fragment.key, lines)
        return binding.wrap(lines)

    def surface_rows_changed(self, binding: TuiSurfaceRows, block: int) -> None:
        if self._surface_rows.get(binding.key) is not binding:
            return
        row = self._fragment_slots.get(binding.key)
        if row is None:
            self.range_changed()
            return
        lines = row.lines
        if lines.update_surface_block(binding, block):
            first = lines.block_offsets[block]
            self.refresh(Region(0, row.first + first, self._width,
                                lines.prepared_blocks[block].height))
        else:
            self.range_changed()

    def _message_pump_closing(self) -> None:
        for binding in self._surface_rows.values():
            binding.close()
        self._surface_rows.clear()
        super()._message_pump_closing()

    def _scroll_surface(self, y: int, delta: float) -> bool:
        slot = bisect_right(self._starts, y) - 1
        if slot < 0:
            return False
        fragment, first, lines = self._layout[slot]
        binding = self._surface_rows.get(fragment.key)
        if binding is None:
            return False
        block = bisect_right(lines.block_offsets, y - first) - 1
        return binding.scroll(block, delta)

    @on(MouseScrollDown)
    def scroll_live_down(self, event: MouseScrollDown) -> None:
        if self._scroll_surface(event.y, self.app.scroll_sensitivity_y):
            event.stop()
            event.prevent_default()

    @on(MouseScrollUp)
    def scroll_live_up(self, event: MouseScrollUp) -> None:
        if self._scroll_surface(event.y, -self.app.scroll_sensitivity_y):
            event.stop()
            event.prevent_default()

    @property
    def history(self) -> LineHistory:
        return self.query_ancestor(LineHistory)

    @property
    def line_sets(self) -> tuple[Lines, ...]:
        return tuple(lines for _, _, lines in self._layout)

    def toggleable_fragments(self) -> tuple[HistoryFragment, ...]:
        return self.prepared.fragments_in_range

    def apply_fragment_shown(
        self, target: HistoryFragment, changes: list[tuple[HistoryFragment, Shown]]
    ) -> None:
        self.hold_fragment_top(self.history.window, target.key)
        self.run_worker(self.history._show(changes), group="message-details")

    @property
    def line_width(self) -> int:
        """The width this page last laid out at; reading it never forces layout."""
        return self._width

    @property
    def line_count(self) -> int:
        return self._height

    @property
    def rows_measured(self) -> bool:
        """Whether the rows this page reports are those of the messages it has now."""
        return self._measured

    @on(Mount)
    def on_mount(self) -> None:
        self.history.window.page_views.add(self)

    def invalidate_lines(self) -> None:
        for fragment in self.prepared.fragments:
            fragment.invalidate_lines()
        self.range_changed()

    def lines_replaced(self, fragments: Iterable[TranscriptFragment]) -> None:
        """These fragments of this page now hold new lines; each one's rows decide whether they
        repaint in their measured box or the page measures again."""
        theme = self.app.colours.line_theme
        change: RowChange = RepaintRows()
        for fragment in fragments:
            row = self._fragment_slots.get(fragment.key, NOT_LAID_OUT)
            change = fragment._lines.replacing(row, self._width, theme).joined(change)
        change.apply(self)

    def repaint_row(self, slot: int, lines: BlockLines) -> None:
        """New lines of the measured height take that row's place."""
        fragment, first, _measured = self._layout[slot]
        self._layout[slot] = (fragment, first, lines)
        self.refresh(Region(0, first, self._width, lines.height))

    def range_changed(self) -> None:
        """The prepared range, its lines or the filter changed; the next layout measures the new rows.

        The rows drawn stay the measured ones until then. Drawing the new
        rows in the box of the old ones would show the reader other messages
        for a frame, before layout puts them back on their row.
        """
        self._measured = False
        self.refresh(layout=True)

    def _lines(self, fragment: TranscriptFragment, width: int) -> tuple[BlockLines, BlockLines]:
        """The fragment's own rows, and what draws now: those rows while styled, else the
        styled rows it drew before a status change."""
        theme = self.app.colours.line_theme
        own = fragment.lines_for(width, theme)
        drawn = own.styled_or(partial(fragment.stand_in_lines, width, theme))
        return own, self.bind_surface_rows(fragment, drawn)

    def _style_before_measuring(self, fragments: tuple[TranscriptFragment, ...]) -> None:
        """Style fragments that have no rows yet, then measure: their height is stated once,
        by their styled rows, so the reader is never placed against a stand-in height."""
        if self._style_worker.is_finished:
            # A widget worker: unmount cancels it and a failure is an app error.
            self._style_worker = self.run_worker(self._style_then_measure(fragments), group="style-before-measuring")

    async def _style_then_measure(self, fragments: tuple[TranscriptFragment, ...]) -> None:
        history = self.history
        await history.prepare_fragments(fragments, lambda: self.is_attached,
                                        selected=self.visible_categories, target=history)
        if self.is_attached:
            self.range_changed()

    def _measure(self, width: int) -> None:
        shown = tuple(fragment for fragment in self.prepared.fragments_in_range
                      if fragment.shown_in(self.visible_categories)) if width > 0 else ()
        acquired = tuple((fragment, *self._lines(fragment, width)) for fragment in shown)
        # A stand-in draws a changed fragment only until its own rows arrive: a fragment
        # whose change was recorded off range still asks for them (it painted "Checking"
        # forever after a resize brought it back).
        restyle = tuple(waiting for fragment, own, _lines in acquired for waiting in own.unstyled(fragment))
        if restyle:
            self._style_before_measuring(restyle)
        drawn = tuple((fragment, lines) for fragment, _own, lines in acquired)
        if any(lines.unstyled(fragment) for fragment, lines in drawn):
            # The rows drawn stay the measured ones until these have styled rows.
            return
        if self.is_mounted:
            self.history.window.keep_reader()
        if width != self._width:
            # Native box/arrangement caches can retain A/B/A width variants.
            # Their numeric heights cannot restore this page's row snapshot;
            # retire them when replacing the geometry they were measured from.
            self._invalidate_layout()
        self._width, self._measured = width, True
        retained = {fragment.key for fragment, _lines in drawn}
        for key in tuple(self._surface_rows):
            if key not in retained:
                self._surface_rows.pop(key).close()
        previous = {fragment.key: lines for fragment, _first, lines in self._layout}
        layout, starts, y = [], [], 0
        repaint = []
        if width > 0:
            # Geometry belongs to this layout's width, including rows outside
            # the viewport, and every fragment measured here has styled rows.
            for fragment, lines in drawn:
                if fragment.key in previous and lines is not previous[fragment.key]:
                    repaint.append((y, lines.height))
                layout.append((fragment, y, lines))
                starts.append(y)
                y += lines.height
        self._layout, self._starts, self._height = layout, starts, y
        for first, height in repaint:
            self.refresh(Region(0, first, width, height))
        self._fragment_slots = {fragment.key: LaidOutRow(self, index)
                                for index, (fragment, _first, _lines) in enumerate(layout)}
        if self.is_mounted:
            self.history.request_preparation()

    def prepare_viewport(self, window) -> None:
        """Prepare only the measured rows the window currently exposes."""
        theme = self.app.colours.line_theme
        visible = tuple(self.visible_rows(window))
        if any(lines.width != self._width or not fragment.retains_lines(lines, theme)
               for fragment, _rows, lines in visible):
            self.range_changed()
            return

    @height_dependency(INDEPENDENT_HEIGHT)
    def get_content_height(self, container, viewport, width: int) -> int:
        # The loaded fragments wrapped at this width: the container's height
        # is never read, so an arrangement measured at height 0 is reused.
        if width != self._width or not self._measured:
            self._measure(width)
        return self._height

    def render_line(self, y: int, paint: PaintState) -> Strip:
        # Layout supplies the width through get_content_height; reading size
        # here would look this widget up in the compositor for every row.
        width = self._width
        slot = bisect_right(self._starts, y) - 1
        if slot < 0:
            return selection_painted(self, self.blank_row(width, paint), y)
        fragment, first, lines = self._layout[slot]
        row = y - first
        if row >= lines.height:
            return selection_painted(self, self.blank_row(width, paint), y)
        # Prepared rows span exactly this width (Lines.strips_at).
        strip = lines.strips_at(fragment.link_place)[row]
        history = self.history
        window = history.window
        if window.has_active_arrivals:
            row_position = row / (lines.height - 1) if lines.height > 1 else 0.0
            mix = window.arrival_frame(fragment.key, row_position)
            if mix is not None:
                strip = self.app.colours.paint_rising(
                    replace(mix, start=history.text_background), strip
                )
        return selection_painted(self, self.on_background(strip, paint, y), y)

    def hold_fragment_top(self, window: HistoryWindow, key: FragmentKey) -> None:
        """Keep this page's activated source occurrence at the top while its details change."""
        placed = self.fragment_row(key, 0).location()
        if placed.drawn:
            window.reader_position = FragmentPosition(key, 0, placed.height, block=0)

    def fragment_row(self, key: FragmentKey, block: int) -> FragmentLocation:
        """A source child's first measured row, height and whether the page draws it.

        A hidden fragment lands on the next drawn fragment, otherwise the
        previous one. UnloadedFragment means this page has no drawn destination
        for the source position; source preparation fills an empty range.
        """
        loaded = self.prepared.fragments_in_range
        for at, target in enumerate(loaded):
            if target.key != key:
                continue
            return next((placed for candidate in chain(loaded[at:], reversed(loaded[:at]))
                         if (placed := self._fragment_slots.get(candidate.key, NOT_LAID_OUT)
                             .placed(candidate, key, block)).located), UnloadedFragment())
        return UnloadedFragment()

    @property
    def drawn_fragments(self) -> tuple[TranscriptFragment, ...]:
        """The fragments this page draws rows for, oldest first."""
        return tuple(fragment for fragment, _first, _lines in self._layout)

    def drawn_height(self, fragment: TranscriptFragment) -> int:
        """The rows this page draws for a fragment it draws."""
        return self._fragment_slots[fragment.key].lines.height

    def fragment_placement(self, fragment: TranscriptFragment) -> UndrawnFragment:
        """Where this page draws a fragment, or that it draws none of it."""
        return self._fragment_slots.get(fragment.key, NOT_LAID_OUT).placement(self)

    @property
    def placement(self) -> Unplaced:
        """Where the screen shows this page, including the part scrolled out of view."""
        return arranged(self)

    def shown_row(self, row: int) -> FragmentLocation:
        return self.fragment_at(row) if 0 <= row < self._height else UnloadedFragment()

    def unshown(self) -> FragmentLocation:
        return UnloadedFragment()

    def fragment_under_mouse(self) -> FragmentLocation:
        return self.placement.under(self, self.app.mouse_position.y)

    @property
    def tooltip(self) -> str | None:
        """The full time of the message under the pointer."""
        return self.fragment_under_mouse().tooltip()

    def fragment_at(self, row: int) -> FragmentLocation:
        """The measured child drawn here, with its containing message, or that none is."""
        slot = bisect_right(self._starts, row) - 1
        if slot < 0:
            return UnloadedFragment()
        fragment, first, lines = self._layout[slot]
        if (span := lines.block_span(lambda span: span.contains(row - first))) is None:
            return UnloadedFragment()
        return FragmentSpan.in_page(self, fragment, first, span)

    def visible_rows(self, window: HistoryWindow, margin: int = 0) -> Iterator[tuple[TranscriptFragment, range, Lines]]:
        """Each loaded fragment in the window's viewport, widened by `margin` rows each way,
        with its rows that are in that band."""
        # A page the viewport layout did not place is off screen; computing
        # its offset would rebuild the compositor's whole map.
        for _, offset in window.placements((self,)):
            top = int(window.scroll_y - offset) - margin
            bottom = top + window.outer_size.height + 2 * margin
            slot = max(0, bisect_right(self._starts, top) - 1)
            for index in range(slot, len(self._layout)):
                fragment, first, lines = self._layout[index]
                if first >= bottom:
                    break
                if first + lines.height > top:
                    yield fragment, range(max(0, top - first), min(lines.height, bottom - first)), lines

    def visible_fragments(self, window: HistoryWindow) -> tuple[TranscriptFragment, ...]:
        """The fragments this page draws inside the window's viewport."""
        return tuple(fragment for fragment, _rows, _lines in self.visible_rows(window))


    @classmethod
    def drawn_for(cls, owner: LineHistory, prepared: PreparedTranscriptPage) -> TranscriptPageView:
        view = cls(prepared)
        view.visible_categories = owner.selected_categories
        view.display = False
        return view

    def set_categories(self, selected: frozenset[type[MessageCategory]]) -> None:
        self.visible_categories = selected
        self.range_changed()

    async def select_range(
        self, selected: slice, current: Callable[[], bool],
    ) -> bool:
        if not current():
            return False
        window = self.query_ancestor(LineHistory).window
        async with window.history_lock:
            if not current():
                return False
            async with window.preserve_history():
                return self.prepared.replace_range(self, selected, current)


class LineHistory(ProjectionOwner, SourceNotifications, OpensLinks, TranscriptSourcePreparation, ConversationEntry, LineTarget, VerticalGroup, NativePager):
    """History drawn as lines, a bounded range of pages at a time.

    It owns paging in both directions, lookahead, trimming, the jump to the newest page and the reader's position.
    Its saved rows fade as each fragment arrives (`repaint`). A subclass says what its source is:
    `TranscriptHistory` for a saved transcript, `WireHistory` for a channel or direct conversation.
    """

    # A restricted category selection is shown as a projection read and mounted over the pages.
    restricted_filter = SeekingFilter

    page_view_type = TranscriptPageView
    CACHE_SUBTREE_GEOMETRY = True

    def subtree_geometry_resource(self, *, visible_only: bool):
        """Prepared pages retain their content layout independently of scrolling."""
        return IntrinsicSubtreeGeometry

    def owns_projection(self, projection: ProjectedTranscriptHistory) -> bool:
        return self.filter.owns_projection(projection)

    def draws_projection(self, projection: ProjectedTranscriptHistory) -> bool:
        return self.state.can_draw and self.owns_projection(projection)

    def apply_message_filter(self, selected: frozenset[type[MessageCategory]]) -> None:
        self.projection_changed()

    def starts_agent_activity(self, boundary) -> bool:
        return False

    @cached_property
    def block_cursor(self):
        return FragmentBlockCursor(self)

    def __init__(self, prepared: PreparedTranscriptPage, page_source: PreparedPageSource,
                  *, notification_view: HistoryNotifications, budget: PresentationBudget = HistoryPager.DEFAULT_BUDGET,
                  source_state: TranscriptState) -> None:
        self.notification_view = notification_view
        super().__init__(source_state=source_state, page_source=page_source)
        self.budget = budget
        self.pages = deque([self.page_view_type(
            prepared, batch_size=self.budget.batch_items,
        )])
        self.older = HistoryEdge("↑ Earlier history loads as you scroll")
        self.older.tooltip = "Click or press Enter to load earlier history, including in In/out only mode"
        self.newer = JumpToLatest("↓ Jump to latest")
        self.filter = FilterState.for_selection(self)
        self._fragment_budget = self.budget.max_items

    def acquire_document(self) -> None:
        """The rebuilt pages are mounted: the reader no longer keeps them for a later rebuild."""
        self.page_source.release_held()
        self.filter.overlay.acquire_document()

    def resume_source(self) -> None:
        super().resume_source()
        self.filter.overlay.resume_source()

    @property
    def line_width(self) -> int:
        """Native content width used by preparation and page measurement."""
        return max(0, self.size.width - self.scrollbar_gutter.width)

    async def prepare_rows(self, current: Callable[[], bool], *, window: HistoryWindow,
                           target, selected: frozenset[type[MessageCategory]],
                           rows_needed: int) -> None:
        """Prepare the destination before its first native layout can expose raw rows."""
        window.prepare_history(self)
        if target.line_width <= 0:
            return
        _, limit = window.latest_limits(self.budget)
        position = window.reader_position
        rows_needed, _ = await position.prepare(
            self, current, target, selected, rows_needed, limit,
        )
        await self.filter.prepare_rows(
            current, window=window, target=target, rows_needed=max(0, rows_needed),
        )

    def visible_pages(self) -> list[TranscriptPageView]:
        """This history's laid-out pages, in row order, without visiting retained pages."""
        visible = self.screen._compositor.visible_widgets
        return sorted((page for page in self.pages if page in visible and page.parent is self),
                      key=lambda page: visible[page][0].y)

    def visible_fragments(self) -> tuple[TranscriptFragment, ...]:
        return tuple(fragment for page in self.visible_pages() for fragment in page.visible_fragments(self.window))

    # What a fragment shows

    def _show(self, changes: list[tuple[TranscriptFragment, Shown]]) -> Awaitable[None]:
        """Record requested state before scheduling; keep the old measured rows painted."""
        captured = [(fragment, shown, fragment._lines) for fragment, shown in changes]
        return self._draw_changes([(fragment, shown, previous) for fragment, shown, previous in captured
                                   if fragment.request_show(shown)])

    async def _draw_changes(self, changes: list[tuple[TranscriptFragment, Shown, RowAcquisition]]) -> None:
        """Prepare captured states, then publish only those still requested."""
        changes = [(fragment, shown, previous) for fragment, shown, previous in changes
                   if fragment.shown is shown]
        if not changes:
            return
        width, theme = self.line_width, self.app.colours.line_theme
        in_range = {fragment.key for fragment in self.fragments_in_range}
        drawn = [(fragment, shown, previous) for fragment, shown, previous in changes
                 if fragment.key in in_range and width > 0]
        rendered = await TranscriptLinesBatchRenderTask.render_for(self,
            (LinePreparation(fragment.line_blocks, theme) for fragment, _shown, _previous in drawn),
            previous=(previous for _fragment, _shown, previous in drawn))
        if not self.state.can_draw:
            return
        async with self.window.preserve_history():
            if not self.state.can_draw:
                return
            # A fragment still showing the requested state changes; a drawn one also holds its rows.
            undrawn = {fragment.key for fragment, shown, _previous in changes
                       if fragment.shown is shown} - {fragment.key for fragment, _shown, _previous in drawn}
            changed = undrawn | {fragment.key for (fragment, shown, _previous), (request, lines) in zip(drawn, rendered)
                                 if fragment.shown is shown and request.hold(self, fragment, lines)}
            for page in self.pages:
                held = [fragment for fragment in page.prepared.fragments_in_range if fragment.key in changed]
                if held:
                    page.lines_replaced(held)
        self.window.check_follow()

    def show_details(self, page: TranscriptPageView, fragment: TranscriptFragment, shown: Shown) -> None:
        """Prepare this occurrence's disclosure; retirement never selects a replacement."""
        page.hold_fragment_top(self.window, fragment.key)
        page.run_worker(self._show([(fragment, shown)]), group="message-details")

    def can_expand(self) -> bool:
        return self.block_cursor.current.expandable()

    def is_block_expanded(self) -> bool:
        return self.block_cursor.current.expanded()

    def _set_selected_details(self, details_open: bool) -> None:
        for fragment in self.block_cursor.selected_fragments:
            self.show_details(self.page_holding(fragment.key), fragment,
                              replace(fragment.shown, details_open=details_open))

    def expand_block(self) -> None:
        self._set_selected_details(True)

    def collapse_block(self) -> None:
        self._set_selected_details(False)

    @property
    def drawn_fragments(self) -> tuple[TranscriptFragment, ...]:
        """Every fragment the pages draw rows for, oldest first."""
        return tuple(fragment for page in self.pages for fragment in page.drawn_fragments)

    def fragment_placement(self, fragment: TranscriptFragment) -> UndrawnFragment:
        """The page that draws a fragment and its rows there, or that none does."""
        placement: UndrawnFragment = UNDRAWN
        for page in reversed(self.pages):
            placement = page.fragment_placement(fragment).first_drawn(placement)
        return placement

    def draws_fragment(self, fragment: TranscriptFragment) -> bool:
        return self.fragment_placement(fragment).has_drawn_rows()

    def fragment_under_mouse(self, widget: Widget) -> FragmentLocation:
        """The fragment drawn under the pointer, when `widget` is one of this history's pages."""
        return next((page.fragment_under_mouse() for page in self.pages if page is widget), UnloadedFragment())

    def fragment_shown(self, fragment: TranscriptFragment) -> Unplaced:
        """Where the screen shows a fragment's rows; unplaced while its page is off screen."""
        return self.fragment_placement(fragment).shown()

    def show_fragment(self, fragment: TranscriptFragment) -> None:
        """Scroll just far enough that a fragment's rows are on screen, its first row before its last."""
        self.fragment_placement(fragment).show(self)

    async def reveal_message_head(
        self, fragment: TranscriptFragment, selected: Callable[[], bool],
    ) -> TranscriptFragment:
        """Prepare one viewport at the original message's head, not its clicked render part.
        The fragment the cursor rests on after: the head, or the clicked part when the head stays put."""
        page = self.page_holding(fragment.key)
        original = page.prepared
        head = fragment.message_head(original.fragments)
        first = original.fragments.index(head)
        window = self.window
        head_placement = self.fragment_placement(head)
        if head_placement.head_on_screen(window):
            return fragment
        snapshot = self.source_snapshot()
        revision, width = window.scroll_revision, self.line_width
        current = lambda: (snapshot.current(self) and selected()
                           and window.scroll_revision == revision and self.line_width == width
                           and page in self.pages)
        staged = original.for_view()
        staged.set_fragment_range(slice(first, first))
        height = window.scrollable_content_region.height
        await staged.prepare_rows(
            self, current, target=self, selected=self.selected_categories, end=NEWER_END,
            boundary=first, rows_needed=height + 1, limit=max(self.fragment_limit, height + 1),
        )
        if not current():
            return fragment
        theme = self.app.colours.line_theme
        message_height = sum(part.lines_for(width, theme).height for part in staged.fragments_in_range
                             if part.source_identity == fragment.source_identity)
        if not head_placement.head_hidden(window, message_height):
            return fragment
        # When the head is already laid out on the current page and animations are enabled,
        # glide its head smoothly into view through the shared `HeadReveal` transition.
        if head_placement.reveal_head(window, head.key):
            return head
        # A head with no drawn child has no row to place the reader on.
        if (span := head.lines_for(width, theme).block_span(lambda span: span.drawn)) is None:
            return fragment
        return await self._place_reader_at_head(head, fragment, page, staged, current, span)

    async def _place_reader_at_head(self, head: TranscriptFragment, fragment: TranscriptFragment,
                                    page: TranscriptPageView, staged: PreparedTranscriptPage,
                                    current: Callable[[], bool], span: BlockSpan) -> TranscriptFragment:
        """Swap in the staged range and hold the reader on the head's first drawn child."""
        window = self.window
        async with window.history_lock:
            if not current():
                return fragment
            async with window.preserve_history():
                if not page.prepared.replace_range(page, slice(staged.start, staged.stop), current):
                    return fragment
                window.release_anchor()
                window.reader_position = FragmentPosition(head.key, 0, span.height, block=span.index)
                self._update_edges()
        return head

    @property
    def source_identity(self):
        return self.page_source.scope, self.page_source.through, self.selected_categories

    def capture_reader_ranges(self) -> tuple[PageFragmentRange, ...]:
        """Retain the original source ranges that a returning reader needs."""
        return tuple(page.prepared.capture_range() for page in self.pages)

    def set_reader_ranges(self, ranges) -> None:
        for page in self.pages:
            for page_range in ranges:
                page.prepared.restore_range(page_range)
        self.filter.overlay.set_reader_ranges(ranges)

    async def restore_reader_ranges(self, ranges, current: Callable[[], bool]) -> bool:
        """A kept native view loads the same source suppliers before paint.

        Parked reconstruction sets source demand before composition. A live
        page still has its preceding children, so it uses the original range
        transaction to join new membership before evaluating reader placement.
        """
        for page in self.pages:
            for page_range in ranges:
                if page_range.page() is not page.prepared:
                    continue
                if not current():
                    return False
                if page_range.matches_drawn(page.prepared):
                    continue
                await self.prepare_fragments(page_range.members, current,
                                             selected=self.selected_categories, target=self)
                if not await page.select_range(slice(page_range.start, page_range.stop), current):
                    return False
        if not await self.filter.overlay.restore_reader_ranges(ranges, current):
            return False
        if not current():
            return False
        self._update_edges()
        return True

    def projection_changed(self) -> None:
        self.filter = self.filter.changed()
        self._update_edges()
        self.window.prepare_history(self)
        self.request_preparation()

    def projected_source(self, selected) -> ProjectedTranscriptSource:
        page = self.pages[0]
        return ProjectedTranscriptSource(
            page.prepared, self.page_source, RangeCategoryProjection(
                selected, PageFragmentRange(ref(page.prepared), 0, page.prepared.start,
                                           page.prepared.fragments[:page.prepared.start])),
        )

    def projected_history(self, source: ProjectedTranscriptSource, prepared) -> ProjectedTranscriptHistory:
        return ProjectedTranscriptHistory(self, source, prepared)

    @property
    def retained_source_bytes(self) -> int:
        return sum(fragment.retained_bytes for fragment in self.fragments_in_range)

    def compose(self) -> ComposeResult:
        yield self.older
        yield from self.filter.overlay.projection_widgets()
        for page in self.pages:
            page.visible_categories = self.selected_categories
            yield page
        yield self.newer

    @on(Mount)
    async def on_mount(self) -> None:
        await self._finish_mount()
        self.state.mounted(self)

    async def _finish_mount(self) -> None:
        await self._page_added(self.pages[0].prepared.page, self.pages[0].prepared.fragments)
        self._update_edges()
        self.observe_source()

    def _update_edges(self) -> None:
        shown = bool(self.selected_categories)
        older, newer = shown and self.filter.older_visible, shown and NEWER_END.visible_more(self)
        if (older, newer) != (self.older.display, self.newer.display):
            # The edge rows are above and below the reader's.
            self.window.keep_reader()
            self.older.display, self.newer.display = older, newer

    def _size_updated(self, size: Size, virtual_size: Size, container_size: Size, layout: bool=True) -> bool:
        # Edges are read from this history's laid-out box. A check made
        # before layout gave it one (a filter just chosen, a first page) finds
        # none, and a history shorter than its window changes no size but its own.
        changed = super()._size_updated(size, virtual_size, container_size, layout)
        if changed:
            self.request_preparation()
        return changed

    @on(JumpToLatest.Requested)
    def on_jump(self, event: JumpToLatest.Requested) -> None:
        event.stop()
        self.window.jump_to_latest()

    @on(HistoryEdge.Requested)
    def on_earlier_history(self, event: HistoryEdge.Requested) -> None:
        event.stop()
        self.window.lookahead.request_older()
        self.filter.request_older()

    def repaint(self, fragments: tuple[TranscriptFragment, ...] = (), *, continuing=()) -> None:
        if fragments and self.is_attached:
            # Unified arrival entry point (`AnimatesArrivals`): saved messages, tool calls,
            # thinking traces, drafts, and live blocks share one fade + glide coordinator
            # with Qt (`QtConversationHistory.repaint`).
            self.window.arrive_fragments(fragments, live=False)
        if fragments or continuing:
            changed = {fragment.key for fragment in (*fragments, *continuing)}
            for page in self.pages:
                if any(key in page._fragment_slots for key in changed):
                    page.refresh()


class CommittedHistory(LineHistory, CommittedHistoryBase):
    """A saved source block that precedes the conversation's live tail. The behaviour body
    is on `client/committed_history.py:CommittedHistoryBase`; this class pairs it with
    Textual's `LineHistory` so TUI gets Textual-widget bases alongside the shared body.
    Qt's `qt/history.py:QtTranscriptHistory` is the parallel pairing on the Qt side."""

class ConversationHistory[ViewT](LineHistory, ConversationPager):
    """A conversation owns its source binding and initial history state."""

    page_source: ReplaceablePageSource

    def __init__(self, *args, view: ViewT, **kwargs) -> None:
        self.view = view
        super().__init__(*args, **kwargs)

    @classmethod
    def empty_source(cls, view, through):
        return ClosedHistory(through, view.app.preparation)

    @classmethod
    def empty(cls, *, view, notification_view):
        prepared = cls.empty_page()
        return cls(prepared, cls.empty_source(view, prepared.page.after),
                   view=view, notification_view=notification_view, source_state=cls.initial_state(view))


class TranscriptHistory[ViewT](CommittedHistory, ConversationHistory[ViewT], ReportsCoveredPages):
    """The line history of a saved transcript.

    Its pages stand in for the conversation's live blocks: it reports which
    events it covers, follows the committed end of the transcript, and can be
    parked with a tab and rebuilt from what was parked.
    """

    fragment_classes = TEXTUAL_FRAGMENT_CLASSES

    @classmethod
    def initial_state(cls, view):
        return view.query_ancestor(SessionScope).thread_identity.transcript_state()

    @classmethod
    def empty_page(cls):
        return PreparedTranscriptPage.empty(UnreadTranscriptPage())

    @classmethod
    def empty_source(cls, view, through):
        return SavedTranscript(view.transcript, through, view.app.preparation,
                               fragments=cls.fragment_classes)

    async def restore_source(self, source: PreparedPageSource, current) -> None:
        """Put the parked pages back into the same mounted reader."""
        pages = source.held_pages
        if not pages or source.closed:
            raise ValueError("No kept transcript range")
        await self.retire_source()
        retired = tuple(self.pages)
        self.page_source = source
        self._source_state = ParkedSourceTranscript(LiveTranscript())
        self.pages = deque(TranscriptPageView(page, batch_size=self.budget.batch_items)
                           for page in pages)
        self.filter = FilterState.for_selection(self)
        projected = source.projection_source
        if projected.held_pages:
            projection = ProjectedTranscriptHistory.from_source(projected, owner=self)
            self.filter = Filtered(self, projection)
        await self.notification_view.prepare_history(self, current, window=self.window)
        if current():
            await self.mount(*self.pages, before=self.newer)
            await self.remove_children(retired)
            self.acquire_document()

class NoProjectionOwner(ProjectionOwner):
    """The source view a projection outlived: it owns and draws no projection."""

    def draws_projection(self, projection: ProjectedTranscriptHistory) -> bool:
        return False


NO_PROJECTION_OWNER = NoProjectionOwner()


class ProjectedTranscriptHistory(CommittedHistory):
    """A filtered source view with the ordinary pager's loading and eviction policy."""

    def __init__(self, owner: LineHistory, source: ProjectedTranscriptSource,
                 prepared: PreparedTranscriptPage) -> None:
        self._projection_owner = ref(owner)
        super().__init__(prepared, source, budget=owner.budget,
                         notification_view=owner.notification_view, source_state=LiveTranscript())

    def _owner(self) -> LineHistory | NoProjectionOwner:
        """The weak reference decoded once: the live source view, or none."""
        return self._projection_owner() or NO_PROJECTION_OWNER

    @classmethod
    def from_source(cls, source: ProjectedTranscriptSource, *, owner: LineHistory):
        if not source.held_pages or source.closed:
            raise ValueError("No kept projected range")
        history = cls(owner, source, source.held_pages[0])
        history.pages.extend(TranscriptPageView(
            page, batch_size=owner.budget.batch_items,
        ) for page in source.held_pages[1:])
        history._source_state = ParkedSourceTranscript(LiveTranscript())
        return history

    @property
    def older_page_available(self) -> bool:
        return self.source_ready and OLDER_END.visible_more(self)

    def request_older(self) -> None:
        if self.older_page_available:
            self.request_page(OLDER_END)

    async def load_older(self) -> None:
        if self.older_page_available:
            await self.reserve_source_work().execute(self, partial(self._prepare_edge, OLDER_END))

    @property
    def state(self) -> TranscriptState:
        return super().state.for_projection(self, self._owner())

    @property
    def follows_source_tail(self) -> bool:
        # This window is a historical prefix, not the live main tail.
        return False

    def projection_widgets(self):
        return (self,)

    def reads(self, source) -> bool:
        return self.page_source is source

    @property
    def coverage_events(self) -> Iterator[TranscriptEvent]:
        return (event for page in self.pages for fragment in page.prepared.fragments for event in fragment.events)

    async def _page_added(self, page: TranscriptPage, fragments: tuple[TranscriptFragment, ...]) -> None:
        owner = self._owner()
        if owner.owns_projection(self):
            await owner._page_added(replace(page, events=tuple(
                event for fragment in fragments for event in fragment.events
            )), fragments)
