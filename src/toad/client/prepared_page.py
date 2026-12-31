"""Prepared transcript page values, drawn ranges, and parked projection bases."""

import asyncio
import sys
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from itertools import islice
from math import ceil
from time import monotonic
from weakref import ReferenceType, ref

from agent_comms.execution.transcript_sources import (
    TranscriptCursor,
    UnreadTranscriptCursor,
)
from agent_comms.messaging.sent_message import OutgoingMessageReference
from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.nominal.field_codec import ContentExclude
from agent_comms.transcript.transcript_wire import TranscriptPage
from agent_comms.ui_model.message_category import MessageCategory
from toad.client.fragments import HistoryFragment
from toad.client.history_preparation import PageEnd, PageRequest
from toad.client.row_preparation import MeasuresFragments

WHOLE_PAGE = sys.maxsize
"""Rows asked of a page whose every fragment is wanted, up to the item limit."""


class DrawnPage:
    """A native view drawing one prepared page's range; a range change asks it to measure again."""

    prepared: PreparedTranscriptPage

    @abstractmethod
    def range_changed(self) -> None: ...


@dataclass
class PreparedTranscriptPage:
    """One transcript page's immutable fragments and the range a view draws."""

    page: TranscriptPage
    fragments: tuple[HistoryFragment, ...]
    retained_bytes: int
    outgoing_coverage: frozenset[OutgoingMessageReference] = field(kw_only=True)
    fragment_range: tuple[int, int] | None = None

    def __deepcopy__(self, memo):
        """Copy page-local fields; keep the original source and fragments."""
        return replace(self)

    @classmethod
    def measured(cls, page, fragments: tuple[HistoryFragment, ...], **view):
        coverage = frozenset(reference for fragment in fragments
                             for reference in fragment.outgoing_sources)
        prepared = cls(page, fragments, 0, outgoing_coverage=coverage, **view)
        prepared.measure_sources()
        return prepared

    @property
    def source_payload_bytes(self) -> int:
        return sum(256 + 4 * event.text_size for event in self.page.events)

    def measure_sources(self) -> None:
        """The page owns its events; each fragment owns only its acquired rows."""
        self.retained_bytes = (256 + 64 * len(self.outgoing_coverage)
                               + self.source_payload_bytes
                               + sum(fragment.retained_bytes for fragment in self.fragments))

    @classmethod
    def empty(cls, page):
        return cls.measured(page, ())

    def project(self, fragments: tuple[HistoryFragment, ...]):
        if len(fragments) == len(self.fragments) and all(
                selected is original for selected, original in zip(fragments, self.fragments)):
            return self.for_view()
        return type(self).measured(self.page, fragments)

    def configure(self, *, batch_size: int) -> None:
        if self.fragment_range is None:
            self.set_fragment_range(slice(max(0, len(self.fragments) - batch_size), len(self.fragments)))

    @property
    def fragments_in_range(self):
        return self.fragments[self.start:self.stop]

    async def prepare_rows(self, view, current: Callable[[], bool], *,
                           target: MeasuresFragments, selected: frozenset[type[MessageCategory]],
                           boundary: int, end: PageEnd, rows_needed: int, limit: int,
                           wave_size: int = 0) -> int:
        """Select one directional range from its actual rendered rows.

        Latest destinations and ordinary edge travel use the same selection.
        This is a staged page: its range cannot change the mounted reader until
        the source owner publishes it under its original fences.
        """
        take = rows = 0
        start = stop = boundary
        indices = iter(end.indices(self, boundary))
        batch_cap = wave_size or 2 * view.budget.batch_items
        while take < limit and rows < rows_needed:
            max_take = min(batch_cap, limit - take)
            est_target = max(1, ceil((rows_needed - rows) * 1.1))
            min_batch = min(4, max_take)
            batch_indices: list[int] = []
            est_rows = 0
            for index in islice(indices, max_take):
                batch_indices.append(index)
                fragment = self.fragments[index]
                if fragment.shown_in(selected):
                    est = target.estimated_fragment_height(fragment)
                    if est > 0:
                        est_rows += est
                        if len(batch_indices) >= min_batch and est_rows >= est_target:
                            break
            batch = tuple(batch_indices)
            if not batch:
                break
            await view.prepare_fragments(tuple(self.fragments[index] for index in batch),
                                         current, target=target, selected=selected)
            if not current():
                return 0
            # Yield between synchronous UI-thread measurements (Qt QTextDocument layout)
            # whenever a slice exceeds 2 ms so 120 Hz touch flings keep painting smoothly.
            slice_start = monotonic()
            for index in batch:
                if monotonic() - slice_start >= 0.002:
                    await asyncio.sleep(0)
                    if not current():
                        return 0
                    slice_start = monotonic()
                fragment = self.fragments[index]
                take += 1
                start, stop = min(start, index), max(stop, index + 1)
                rows += (target.selection_height(fragment)
                         if fragment.shown_in(selected) else 0)
                if rows >= rows_needed:
                    break
        self.set_fragment_range(slice(start, stop))
        return rows

    @property
    def start(self):
        return self.fragment_range[0]

    @property
    def stop(self):
        return self.fragment_range[1]

    def set_fragment_range(self, selected: slice) -> None:
        self.fragment_range = selected.start, selected.stop

    def capture_range(self) -> PageFragmentRange:
        return PageFragmentRange(ref(self), self.start, self.stop, self.fragments[self.start:self.stop])

    def restore_range(self, fragment_range: PageFragmentRange) -> None:
        if fragment_range.page() is not self:
            return
        if len(fragment_range.members) != fragment_range.stop - fragment_range.start:
            raise RuntimeError("Original transcript suppliers do not cover their range")
        self.set_fragment_range(slice(fragment_range.start, fragment_range.stop))

    # A page draws its selected fragments as lines: drawing moves a range,
    # it never mounts or removes native members.
    async def extend(
        self, view: DrawnPage, prepared: PreparedTranscriptPage, current: Callable[[], bool],
    ) -> bool:
        """Accept the staged rows; the range owner alone combines its membership."""
        if not current():
            return False
        if prepared.fragments is not self.fragments:
            raise ValueError("Transcript input replacement requires a new prepared page")
        selected = slice(min(self.start, prepared.start), max(self.stop, prepared.stop))
        return self.replace_range(view, selected, current)

    def replace_range(self, view: DrawnPage, selected: slice, current: Callable[[], bool]) -> bool:
        if not current():
            return False
        if self.fragment_range != (selected.start, selected.stop):
            self.set_fragment_range(selected)
            view.range_changed()
        return True

    def same_source(self, other: PreparedTranscriptPage) -> bool:
        """Keep original suppliers only when declared page content is unchanged."""
        # Filtered/restyled results must retain their distinct supplier tuples.
        # Core's content projection excludes read annotations without discarding
        # the fresh witness carried by each acquired page.
        return (self.fragments is other.fragments
                and FieldCodec.project(self.page, ContentExclude)
                == FieldCodec.project(other.page, ContentExclude))

    def for_view(self) -> PreparedTranscriptPage:
        """An independent view owns its drawing range and loaded source data.

        The worker's immutable source/syntax remains reusable. Its stored page
        never acquires a frontend document or another projection's lifetime.
        """
        return replace(self, fragment_range=None)


@dataclass(frozen=True, eq=False)
class PageFragmentRange:
    """Reading demand holds this actual page's bounded source acquisitions.

    Reader intent retains its bounded original members, never the whole page.
    The drawn range can move independently of these source slots.
    Another page or projection never owns them merely because its backend
    interval happens to be equal.
    """

    page: ReferenceType[PreparedTranscriptPage] = field(repr=False)
    start: int
    stop: int
    members: tuple[HistoryFragment, ...] = field(repr=False)

    def __eq__(self, other):
        if not isinstance(other, PageFragmentRange):
            return NotImplemented
        return ((page := self.page()) is not None and page is other.page()
                and self.start == other.start and self.stop == other.stop)

    def matches_drawn(self, prepared: PreparedTranscriptPage) -> bool:
        """Whether ``prepared`` already draws this exact slice of identical fragment objects."""
        if prepared.start != self.start or prepared.stop != self.stop:
            return False
        drawn = prepared.fragments_in_range
        return len(drawn) == len(self.members) and all(
            fragment is member for fragment, member in zip(drawn, self.members)
        )


class HeldProjection(ABC):
    """The parked projection's pages, accounting and lifetime."""

    held_pages: tuple[PreparedTranscriptPage, ...]

    @property
    @abstractmethod
    def retained_source_bytes(self) -> int: ...

    @abstractmethod
    def measure_projection(self) -> None: ...

    @abstractmethod
    def close(self) -> None: ...


class NoProjection(HeldProjection):
    held_pages = ()
    retained_source_bytes = 0

    def measure_projection(self) -> None:
        pass

    def close(self) -> None:
        pass


class TranscriptNoProgress(ValueError):
    """A page read returned no new edge while its end still claimed more."""

    def __init__(self, request: PageRequest, through: TranscriptCursor, page: TranscriptPage) -> None:
        super().__init__(
            f"Transcript history made no cursor progress: {type(request.end).__name__} "
            f"from {request.cursor!r} through {through!r} returned before={page.before!r} "
            f"after={page.after!r} has_older={page.has_older} has_newer={page.has_newer} "
            f"events={len(page.events)}")


@dataclass(frozen=True)
class UnreadTranscriptPage:
    """The view before a saved page has been read, not a storage snapshot."""

    events: tuple = ()
    before: TranscriptCursor = field(default_factory=UnreadTranscriptCursor)
    after: TranscriptCursor = field(default_factory=UnreadTranscriptCursor)
    has_older: bool = False
    has_newer: bool = False
