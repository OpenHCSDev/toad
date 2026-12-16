"""Shared reader paging window contract and placement/anchoring mixin."""

from abc import abstractmethod
import asyncio
from collections.abc import Iterator
from contextlib import AsyncExitStack, asynccontextmanager, contextmanager
from dataclasses import replace

from toad.client.history_changes import PinnedHeader
from toad.client.history_preparation import NEWER_END
from toad.client.presentation_budget import PresentationBudget
from toad.client.reader_position import (
    UNSHOWN_READER,
    LatestPosition,
    ReaderPosition,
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


class ReaderPlacement:
    """What every frontend's PagingWindow does with its answers: End, settling the reader's
    travel and placing the reader. A concrete mixin with no base, so a window lists it
    before contracts that only declare jump_to_latest while PagingWindow's hooks stay
    after its scroll widget, out of super()'s way."""

    def jump_to_latest(self) -> None:
        """Follow the source tail, including pages outside the mounted window."""
        latest = LatestPosition.hold(self)
        self.destination()
        for history in tuple(self.histories):
            if NEWER_END.visible_more(history):
                history.request_latest(latest)

    def destination(self) -> None:
        """End: prepare the destination in one burst, not every page between."""
        self.lookahead.observe(self.scroll_y)
        self.lookahead.destination(self.viewport_rows)
        self.request_preparation()

    def _settle(self) -> None:
        self.lookahead.settle()
        self.request_preparation()

    def latest_limits(self, budget: PresentationBudget) -> tuple[int, int]:
        """One native destination's row capacity and bounded fragment budget."""
        return (self.presentation_budget.runway_rows(self.viewport_rows),
                self.lookahead.destination_batch(budget, self.viewport_rows))

    def first_paint_limits(self, budget: PresentationBudget) -> tuple[int, int]:
        """First-paint row capacity for an empty view so frame 1 lands immediately instead of
        blocking on the full 5-viewport off-screen runway."""
        return (self.presentation_budget.first_paint_rows(self.viewport_rows),
                self.lookahead.destination_batch(budget, self.viewport_rows))

    def check_follow(self) -> bool:
        """Keep a following reader on the tail, unless a change is open (its own layout
        places them); True when that scrolled the window."""
        return self.history_change.check_follow(self)

    def gliding_to_end(self) -> bool:
        """Whether a glide owns the way to the tail. A window whose toolkit animates its own
        scroll (Textual) has none."""
        return False

    def release_anchor(self) -> None:
        """The reader stops following the tail, and whatever travel was under way ends
        where they are."""
        if self.follows_tail:
            self.end_travel()
            self.anchor(False)

    def end_travel(self) -> None:
        """The reader's travel ends where they are. A window that scrolls at once (Qt) has
        no destination ahead of it."""

    content_top = 0
    """The viewport's first row in the window's own coordinates."""

    def message_too_tall(self, height: int) -> bool:
        """A message taller than the viewport needs its head placed; a short one stays put."""
        return height > self.content_rows

    def message_head_hidden(self, height: int, head_y: int) -> bool:
        """A tall message whose head row is above the viewport needs its head placed."""
        return self.message_too_tall(height) and head_y < self.content_top

    @contextmanager
    def layout_scroll(self):
        """Scrolling inside is layout keeping the reader in place, not the reader moving.

        The reader's own travel is moved by the same rows, so it continues from the new
        place: the read-ahead's measure, and whatever the toolkit has under way
        (`shift_travel`).
        """
        restoring, previous, destination = self._restoring, self.scroll_y, self.scroll_target_y
        self._restoring = True
        try:
            yield
        finally:
            try:
                if not restoring:
                    if rows := self.scroll_y - previous:
                        self.shift_travel(rows, destination)
                    self.lookahead.relocated(rows)
            finally:
                self._restoring = restoring

    @abstractmethod
    def shift_travel(self, rows: float, destination: float) -> None:
        """Layout moved the reader `rows` while they were travelling to `destination`: the
        toolkit's travel under way (a scroll animation, a finger's drag or fling) goes on
        from the new place to the same rows."""

    @asynccontextmanager
    async def preserve_history(self):
        """Change what this window draws with the reader kept on their message.

        One change (`history_change`) is open while the window's native rows are held
        for it (`tree_change`), and stays open past that hold until the layout that shows
        it has put the reader back: a change entered inside another joins it, and a layout
        cannot finish while the rows are held.
        """
        async with AsyncExitStack() as shown:
            async with self.tree_change():
                await shown.enter_async_context(self.history_change.opened(self))
                yield

    def reader_for_layout(self) -> ReaderPosition:
        """The kept position as this layout can place it; a window the layout does not draw places none."""
        if not self.shown:
            return UNSHOWN_READER
        self.reader_position = self.reader_position.for_layout(self, self.reader_position)
        return self.reader_position

    def place_layout_reader(self) -> bool:
        """After a layout: put the reader back on the kept position; True when that scrolled.
        A following reader with an active arrival glide lets the glide own the way to the tail."""
        if self.follows_tail and self.gliding_to_end():
            return False
        return self.reader_for_layout().placed_by_layout(self)

    def place_reader(self) -> bool:
        """Put the reader on the kept position in the layout just made; True when that scrolled the window.

        A layout runs over loop turns and the reader can scroll meanwhile.
        Their movement shifts the kept position, so the position kept now is
        the one placed. One that names widgets this layout did not measure
        (kept after the layout started) is placed by the layout that follows.
        A following reader with an active arrival glide keeps gliding smoothly instead
        of being snapped to the tail by post-refresh settlement (`_complete_latest`).
        """
        if self.follows_tail and self.gliding_to_end():
            return False
        position = self.reader_position
        if not position.laid_out(self):
            return False
        previous = self.scroll_y
        with self.layout_scroll():
            self.reader_position = position.placed(self, position.place(self))
        return self.scroll_y != previous

    def follow_latest(self) -> None:
        """Follow the latest message on a request the reader already made; not a new movement."""
        with self.layout_scroll():
            self.anchor()
