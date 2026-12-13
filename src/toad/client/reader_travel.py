"""Directional scroll travel measurement, runway accounting, and read-ahead demand."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from math import ceil
from time import get_clock_info, monotonic
from typing import ClassVar

from toad.client.history_preparation import NEWER_END, OLDER_END, PageEnd
from toad.client.presentation_budget import PresentationBudget
from toad.client.reader_position import ReaderWindow
from toad.heap import HEAP


class OffScreenRunway:
    """A history the screen does not show: nothing is read ahead for it."""

    def read_rows(self, preparation: DirectionalPreparation, history, end: PageEnd) -> int:
        return 0

    def edge_chunk_rows(
        self, demand: PreparationDemand, end: PageEnd, viewport_rows: int, missing: int,
    ) -> int:
        """Rows to mount in one edge extension pass when the history is off screen."""
        return max(1, missing)

    def prepare_source(self, preparation: DirectionalPreparation, history) -> None:
        """An off-screen history requests no source page."""


@dataclass(frozen=True)
class Runway(OffScreenRunway):
    """Published rows of one history above and below the viewport."""

    above: int
    below: int

    def read_rows(self, preparation: DirectionalPreparation, history, end: PageEnd) -> int:
        # Fill a visible hole even without scroll input; only the demand
        # predicts rows beyond that already-visible need.
        missing = min(preparation.window.unfilled_rows, -end.rows_toward(self))
        return max(0, missing, preparation.demand.read_rows(preparation, history, end, self))

    def edge_chunk_rows(
        self, demand: PreparationDemand, end: PageEnd, viewport_rows: int, missing: int,
    ) -> int:
        """When the reader is starving (< 1 viewport of runway toward `end`), mount a fast
        1.5-viewport wave first so older rows appear immediately; off-screen runway refills
        mount `demand.chunk_viewports` (2 stationary, 3 moving) per pass."""
        vp = max(1, viewport_rows)
        if end.rows_toward(self) < vp:
            return max(1, min(max(1, missing), ceil(vp * 1.5)))
        return max(vp * 2, min(max(1, missing), vp * demand.chunk_viewports))

    def prepare_source(self, preparation: DirectionalPreparation, history) -> None:
        if history.follows_source_tail and NEWER_END.visible_more(history):
            preparation.window.jump_to_latest()
        elif not history.draws_rows and NEWER_END.visible_more(history):
            # A filter can hide the whole loaded range. Ask the ordinary
            # source owner for the next range, not an invented row at its end.
            history.request_page(NEWER_END)
        else:
            history.filter.prepare_edges(preparation, history, (OLDER_END, NEWER_END))


class PreparationDemand(ABC):
    """One scroll intent; its cases own prediction and incoming travel.

    Every ordinary intent fills the runway declared by ``PresentationBudget``.
    Members differ only in what extends that runway and which edge may satisfy
    it.  Settling input removes velocity; it does not revoke the buffer.
    """

    prefetch_pages: ClassVar[int] = 1
    chunk_viewports: ClassVar[int] = 2

    @abstractmethod
    def rows(self, horizon: float) -> float: ...

    def moved(self, travel: float, elapsed: float, *, reversal_threshold: float = 0.0) -> PreparationDemand:
        return MovingPreparation(travel, elapsed)

    def accepts_result(self, end: PageEnd) -> bool:
        """Whether this edge can satisfy the intent; stationary accepts either edge."""
        return True

    def read_rows(
        self, preparation: DirectionalPreparation, history, end: PageEnd, runway: Runway,
    ) -> int:
        """Rows this edge still owes the shared prepared runway."""
        if not self.accepts_result(end):
            return 0
        ahead = preparation.ahead_rows(preparation.window.viewport_rows)
        return max(0, ceil(ahead) - end.rows_toward(runway))

    def source_read(self) -> None:
        """Only a bounded destination counts the pages its request read."""

    def prepare_ahead(self, preparation: DirectionalPreparation, history, page, end: PageEnd) -> None:
        """Warm adjacent transport pages and pre-render entry fragments off the UI loop
        whenever this intent accepts `end`, pipelining 2 pages ahead during fast flings."""
        if self.accepts_result(end):
            history.start_read_ahead(page, end, depth=self.prefetch_pages)

    def destination_painted(self) -> PreparationDemand:
        return self


class StationaryPreparation(PreparationDemand):
    def rows(self, horizon: float) -> float:
        return 0


@dataclass
class MovingPreparation(PreparationDemand):
    """One gesture's measured travel: its accumulated rows over its accumulated time.

    Terminal input arrives in clumps (several wheel reports in one read), so the gap
    between two reports says nothing about speed; the gesture's whole distance over
    its whole duration does, however the reports were batched.
    """

    prefetch_pages: ClassVar[int] = 2
    chunk_viewports: ClassVar[int] = 3

    travel: float
    seconds: float
    counter_travel: float = 0.0

    @property
    def velocity(self) -> float:
        return self.travel / self.seconds

    def moved(self, travel: float, elapsed: float, *, reversal_threshold: float = 0.0) -> PreparationDemand:
        if self.travel * travel > 0:
            # Continue measuring this direction; reset any sub-threshold opposite jitter.
            self.counter_travel = 0.0
            self.travel += travel
            self.seconds += elapsed
            return self
        # On a touchscreen drag (QScroller at 90Hz), a 1-2px capacitive jitter or lift
        # drift in the opposite direction is not a reversal: flipping immediately aborted
        # in-flight older-page fetches and suppressed reads until settle fired 200ms after
        # scrolling stopped. Require sustained opposite travel beyond the threshold to flip.
        self.counter_travel += travel
        if abs(self.counter_travel) < reversal_threshold:
            return self
        return super().moved(self.counter_travel, elapsed, reversal_threshold=reversal_threshold)

    def rows(self, horizon: float) -> float:
        return self.velocity * horizon

    def accepts_result(self, end: PageEnd) -> bool:
        return end.accepts_velocity(self.velocity)


@dataclass
class DestinationPreparation(PreparationDemand):
    target_rows: int
    pages_read: int = 0

    def rows(self, horizon: float) -> float:
        return self.target_rows

    def moved(self, travel: float, elapsed: float, *, reversal_threshold: float = 0.0) -> PreparationDemand:
        # End's own destination layout is not an intermediate scroll demand.
        # An explicit reversal immediately replaces the burst.
        return super().moved(travel, elapsed, reversal_threshold=reversal_threshold) if travel < 0 else self

    def accepts_result(self, end: PageEnd) -> bool:
        # A newer destination supersedes older work through its source snapshot.
        return end.accepts_destination

    def read_rows(self, preparation: DirectionalPreparation, history, end: PageEnd, runway: Runway) -> int:
        if not self.accepts_result(end):
            return 0
        edge = end.edge(history.pages).prepared
        if not end.can_extend(edge) and not preparation.budget.can_read_destination(self.pages_read):
            return 0
        return max(0, self.target_rows - history.drawn_extent[0])

    def source_read(self) -> None:
        self.pages_read += 1

    def destination_painted(self) -> PreparationDemand:
        return StationaryPreparation()


class DirectionalPreparation:
    """Measured travel during preparation, owned by the existing viewport.

    Idle expiry measures input cadence, not a renderer's frame rate. Measured
    accepted source and foreground body delivery supply the prediction horizon,
    including source reads, worker waits and native widget construction.
    The presentation budget bounds how much of that prediction can be retained.
    """

    def __init__(self, window: ReaderWindow) -> None:
        self.window = window
        self.position = 0.0
        self.sampled_at = monotonic()
        self.delivery_seconds = 0.0
        self.demand: PreparationDemand = StationaryPreparation()

    @property
    def budget(self) -> PresentationBudget:
        return self.window.presentation_budget

    def observe(self, position: float) -> bool:
        travel = position - self.position
        if travel:
            self._moved(travel)
            self.position = position
        return bool(travel)

    def requested(self, travel: float) -> None:
        """Measure reader input whose lazy edge has no native travel yet."""
        self._moved(travel)

    def request_boundary(self, travel: float) -> bool:
        """Measure reader input while its lazy source edge has no native travel."""
        window = self.window
        end = OLDER_END if travel < 0 else NEWER_END
        if not end.at_boundary(window) or not any(end.visible_more(h) for h in window.histories):
            return False
        self.requested(travel)
        window._schedule_settle()
        end.leave_tail(window)
        window.request_preparation()
        return True

    def _moved(self, travel: float) -> None:
        now = monotonic()
        elapsed = min(
            self.idle_seconds,
            max(now - self.sampled_at, get_clock_info("monotonic").resolution),
        )
        # Small opposite jitter (a few pixels on touch; under 2 rows on TUI) does not flip
        # direction and abort an in-flight edge fetch; a real reverse scroll still flips.
        reversal_threshold = max(2.0, self.window.viewport_rows * 0.05)
        self.demand = self.demand.moved(travel, elapsed, reversal_threshold=reversal_threshold)
        self.sampled_at = now
        HEAP.reader_moved()

    def relocated(self, compensation: float) -> None:
        """Translate measured travel by the applied reader compensation.

        Restoration is geometry compensation, not another input sample. Keep
        the existing demand's velocity, direction and expiry unchanged.
        """
        self.position += compensation

    def settle(self) -> None:
        self.demand = StationaryPreparation()
        self.delivery_seconds = 0.0
        HEAP.reader_still()

    def destination(self, rows: int, *, pages_read: int = 0) -> None:
        self.demand = DestinationPreparation(self.budget.runway_rows(rows), pages_read)
        self.sampled_at = monotonic()

    def destination_complete(self) -> None:
        """The bottom viewport painted; ordinary idle runway may resume."""
        self.demand = self.demand.destination_painted()
        self.delivery_seconds = 0.0

    def delivered(self, seconds: float) -> None:
        self.delivery_seconds = seconds

    @property
    def idle_seconds(self) -> float:
        return self.budget.scroll_idle_seconds

    @property
    def travel_rows(self) -> float:
        elapsed = monotonic() - self.sampled_at
        if elapsed >= self.idle_seconds:
            return 0
        return self.demand.rows(max(self.budget.lookahead_seconds,
                                   self.delivery_seconds * self.budget.delivery_safety_factor))

    def ahead_rows(self, viewport_rows: int) -> int:
        # Travel is a demand, not a native retention limit. The existing worker
        # and presentation owners independently bound its prepared resources.
        destination = self.window.animated_travel
        baseline = self.budget.runway_rows(viewport_rows)
        return max(baseline, ceil(abs(self.travel_rows)), ceil(abs(destination)))

    def destination_batch(self, budget: PresentationBudget, viewport_rows: int) -> int:
        # A bottom viewport must be complete before its one tree publication.
        # One selected fragment supplies at least one drawn row; visible
        # destination items may exceed the nominal working-set item budget.
        return max(budget.item_limit(0), viewport_rows)

    def read_rows(self, history, end: PageEnd) -> int:
        if not end.visible_more(history):
            return 0
        return self.window.runway(history).read_rows(self, history, end)

    def prepare_source(self, history) -> None:
        """Request the next page from what the screen shows now, not from window state."""
        if not self.window.presenting or not history.selected_categories:
            return
        self.window.runway(history).prepare_source(self, history)

    def request_older(self) -> None:
        """An explicit earlier-history control is demand, even without travel."""
        window = self.window
        self.requested(-max(1, window.content_rows))
        window._schedule_settle()
        window.request_preparation()
