"""Shared reader paging window contract and placement/anchoring mixin."""

from abc import abstractmethod
import asyncio
from collections.abc import Iterator
from dataclasses import replace

from toad.client.history_changes import PinnedHeader
from toad.client.presentation_budget import PresentationBudget
from toad.client.reader_position import (
    ReaderWindow,
)
from toad.client.reader_travel import DirectionalPreparation, OffScreenRunway


class PagingWindow(ReaderWindow):
    """The reader window a history pages within: its lock, budget, read-ahead and the
    geometry read-ahead asks it for. A plain parent beside the toolkit's scroll widget,
    whose own members answer first: list it after that widget, which its hooks would
    otherwise hide from super()."""

    histories: set
    scroll_target_y: float
    max_scroll_y: float

    @property
    def scroll_in_motion(self) -> bool:
        """Whether an active drag, fling, or unsettled scroll burst is moving this window."""
        return False

    lookahead: DirectionalPreparation
    presentation_budget: PresentationBudget
    configuration_state: object
    """The settings of the view this window reads in: its override, else the app's."""

    def apply_buffer_viewports(self) -> None:
        """The history buffer setting changed: prepare and keep that many viewports on
        both sides of the reader (the `history_buffer_viewports` effect)."""
        value = self.configuration_state.fields.ui.history_buffer_viewports
        if value != self.presentation_budget.buffer_viewports:
            self.presentation_budget = replace(self.presentation_budget, buffer_viewports=value)
            self.request_preparation()

    @property
    @abstractmethod
    def history_lock(self) -> asyncio.Lock:
        """Async lock serializing history publication in this window."""

    @abstractmethod
    def tree_change(self):
        """An async context holding this window's native rows while a change is made to them:
        Textual's tree lock; Qt's rows, read again from the pages as it ends."""

    @abstractmethod
    def preserve_history(self):
        """An async context preserving the reader's position across a history mutation."""

    @abstractmethod
    def request_preparation(self) -> None:
        """Prepare the viewport again on the next frame."""

    @abstractmethod
    def _schedule_settle(self) -> None:
        """End the reader's measured travel once input has been idle."""

    @abstractmethod
    def runway(self, history) -> OffScreenRunway:
        """Published rows of `history` above and below the viewport, or that it is off screen."""

    @property
    @abstractmethod
    def animated_travel(self) -> float:
        """Rows a scroll animation still has to travel."""

    @property
    @abstractmethod
    def viewport_rows(self) -> int: ...

    @property
    @abstractmethod
    def content_rows(self) -> int:
        """Rows of the viewport the history's content may fill."""

    @property
    @abstractmethod
    def unfilled_rows(self) -> int:
        """Viewport rows below the last drawn row: a hole to fill without scroll input."""

    def live_message_header(self) -> PinnedHeader:
        """Header of a live block at the viewport's top edge; row-only windows draw none."""
        return PinnedHeader((), 0, 0)

    def placements(self, bodies) -> Iterator[tuple[object, int]]:
        return iter(())

    def placed_live_blocks(self) -> Iterator[tuple[object, int]]:
        return iter(())

    def row_of(self, item) -> int:
        raise LookupError(item)

    @property
    @abstractmethod
    def presenting(self) -> bool:
        """Whether the window is on the screen the reader is looking at."""


