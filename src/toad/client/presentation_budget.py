"""Working-set presentation budgets and native resource accounting."""

from collections.abc import Iterable
from dataclasses import dataclass, fields
from math import ceil
from operator import ge, gt
from typing import Annotated, get_args


@dataclass(frozen=True)
class PresentationBudget:
    """Tunable working-set policy, not transport-page or source-size limits.

    Visible and explicitly protected items may exceed the nominal item budget.
    Loading stays bounded by separate limits; source data is never discarded to
    satisfy a widget budget.
    """

    max_items: Annotated[int, gt] = 64
    batch_items: Annotated[int, gt] = 20
    first_paint_batch_items: Annotated[int, gt] = 4
    reserve_batches: Annotated[int, ge] = 6
    minimum_widgets: Annotated[int, gt] = 300
    widgets_per_row: Annotated[int, ge] = 10
    buffer_viewports: Annotated[int, gt] = 8
    first_paint_viewports: Annotated[float, gt] = 1.25
    destination_pages: Annotated[int, gt] = 4
    lookahead_seconds: Annotated[float, gt] = 3.0
    delivery_safety_factor: Annotated[float, gt] = 3.0
    scroll_idle_seconds: Annotated[float, gt] = 0.4

    def __post_init__(self) -> None:
        for declaration in fields(self):
            value = getattr(self, declaration.name)
            numeric_type, bound = get_args(declaration.type)
            # Python permits an integer wherever a float is declared, but a
            # bool is not a numeric budget. The declaration supplies the bound.
            if type(value) not in (numeric_type, int) or not bound(value, 0):
                raise ValueError(f"{declaration.name} violates its declared {bound.__name__} zero bound")

    def item_limit(self, protected_items: int) -> int:
        return max(self.max_items, protected_items + self.reserve_batches * self.batch_items)

    def widget_limit(self, viewport_rows: int) -> int:
        return max(self.minimum_widgets, viewport_rows * self.widgets_per_row)

    def can_read_destination(self, pages: int) -> bool:
        """A bottom destination has bounded source reads, even for sparse rows."""
        return pages < self.destination_pages

    def can_continue_destination(
        self, pages_read: int, *, opening: bool, has_older: bool, limit: int,
    ) -> bool:
        """Whether a latest-destination fill may read another older source page."""
        if not has_older or limit <= 0:
            return False
        if opening and pages_read >= 2:
            return False
        return self.can_read_destination(pages_read)

    def runway_rows(self, viewport_rows: int) -> int:
        return max(1, viewport_rows) * self.buffer_viewports

    def first_paint_rows(self, viewport_rows: int) -> int:
        """Enough rows to fill the visible viewport immediately on an empty/opening view;
        `prepare_viewport()` fills the full off-screen runway right after frame 1 paints."""
        return ceil(max(1, viewport_rows) * self.first_paint_viewports)

    def fit(self, candidates: Iterable[NativePresentation], required: tuple[NativePresentation, ...],
            viewport_rows: int, max_bytes: int) -> set[NativePresentation]:
        """Visible/protected native bodies first, then ordered bounded resources."""
        kept = set(required)
        widgets = source_bytes = 0
        for owner in candidates:
            count = owner.retained_widget_count
            size = owner.retained_source_bytes + owner.retained_paint_bytes
            if owner not in kept:
                if (widgets + count > self.widget_limit(viewport_rows)
                        or source_bytes + size > max_bytes):
                    continue
                kept.add(owner)
            widgets += count
            source_bytes += size
        return kept

    def runway(self, sequence, first: int, last: int, viewport_rows: int):
        """Native measured bodies on both sides, including stationary reversal."""
        before, after = [], []
        for candidates, selected in ((reversed(sequence[:first]), before),
                                     (iter(sequence[last:]), after)):
            rows = 0
            for owner in candidates:
                selected.append(owner)
                rows += max(1, owner.measured_rows)
                if rows >= self.runway_rows(viewport_rows):
                    break
        # Nearest first on both sides; a side that has run out contributes nothing.
        return [owner for index in range(max(len(before), len(after)))
                for owner in (*before[index:index + 1], *after[index:index + 1])]


class NativePresentation:
    """Native resource costs and requirements; the default owns no resources."""

    @property
    def retained_widget_count(self) -> int:
        return 0

    @property
    def retained_source_bytes(self) -> int:
        return 0

    @property
    def retained_paint_bytes(self) -> int:
        return 0

    def required_presentations(self, screen) -> tuple[NativePresentation, ...]:
        """Resources whose actual native identity must survive this budget pass."""
        return ()
