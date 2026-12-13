"""Frontend row rendering and fragment measurement contracts."""

import asyncio
from abc import abstractmethod
from collections.abc import Callable, Iterable, Sequence
from itertools import islice
from time import monotonic

from toad.client.fragments import HistoryFragment
from toad.no_worker import UnitTask


class HoldsRows:
    """Where rows are rendered and kept: the worker processes render them, and the frontend
    holds each as what it draws (styled terminal lines, a Qt row's formatting). A mixin beside
    a native widget, so it declares its hooks without ABC's metaclass.

    Nothing else turns a row's blocks into what is drawn. A row the pager prepares ahead of the
    reader (`HistoryPager.prepare_fragments`) and a row a view finds unprepared as it draws
    (`RowsAsked`) go through the one loop here."""

    @abstractmethod
    async def render_rows(self, waiting: tuple[object, ...]) -> Sequence[object]:
        """One row per waiting unit, rendered in the worker processes."""

    @abstractmethod
    def hold_row(self, waiting: object, row: object) -> None:
        """Keep a rendered row as the unit's rows at the measure it was rendered for."""

    async def render_and_hold(self, waiting: Iterable[object], batch: int,
                           current: Callable[[], bool] = lambda: True) -> None:
        """Render waiting units across two concurrent worker round trips whenever at least
        four units wait so both render workers stay busy even on medium batches, then hold
        each row. Stops between waves once no longer current."""
        waiting = iter(waiting)
        while current():
            chunk = tuple(islice(waiting, 2 * batch))
            if not chunk:
                return
            if len(chunk) >= 4:
                mid = (len(chunk) + 1) // 2
                wave = (chunk[:mid], chunk[mid:])
                results = await asyncio.gather(*(self.render_rows(units) for units in wave))
            else:
                wave = (chunk,)
                results = (await self.render_rows(chunk),)
            if not current():
                return
            slice_start = monotonic()
            for units, rows in zip(wave, results, strict=True):
                for unit, row in zip(units, rows, strict=True):
                    if monotonic() - slice_start >= 0.002:
                        await asyncio.sleep(0)
                        if not current():
                            return
                        slice_start = monotonic()
                    self.hold_row(unit, row)


class RowsAsked:
    """Rows a view asks for one at a time, each as it draws a row nothing prepared (an
    arrival, a look that changed in place, a width nothing was prepared at): gathered for one
    turn of the event loop, since a layout asks for many, then prepared together by their
    holder's one loop. A view has no other way to get a row rendered, so none is rendered in
    the process that draws."""

    def __init__(self, holder: HoldsRows, batch: int) -> None:
        self.holder, self.batch = holder, batch
        self.waiting: list[object] = []
        self.sending: asyncio.Handle | None = None
        self.running: set[UnitTask] = set()

    def ask(self, unit: object) -> None:
        self.waiting.append(unit)
        if self.sending is None:
            self.sending = asyncio.get_running_loop().call_soon(self.send)

    def send(self) -> None:
        self.sending = None
        waiting, self.waiting = self.waiting, []
        preparing = asyncio.ensure_future(self.holder.render_and_hold(waiting, self.batch))
        self.running.add(preparing)
        preparing.add_done_callback(self.sent)

    def sent(self, preparing: UnitTask) -> None:
        """The rows landed, or their render failed. Nothing awaits these rows, so a failure is
        raised here, into the loop's error report: rows left plain with no error were the
        failure nobody saw."""
        self.running.discard(preparing)
        if not preparing.cancelled():
            preparing.result()

    def drop(self) -> None:
        """Forget the rows asked for and not yet sent."""
        self.waiting.clear()
        if self.sending is not None:
            self.sending.cancel()
            self.sending = None

    def stop(self) -> None:
        """Nothing lands after this: the rows being rendered are let go."""
        for preparing in tuple(self.running):
            preparing.cancel()


class MeasuresFragments(HoldsRows):
    """Where fragments are measured: the rows a fragment takes there at the current width, in
    that frontend's own unit.

    It is also where a fragment's rows are prepared before they are measured: the pager's
    loop (`HistoryPager.prepare_fragments`) asks it which fragments still wait and has them
    rendered and held (`HoldsRows.render_and_hold`)."""

    @abstractmethod
    def fragment_height(self, fragment: HistoryFragment) -> int: ...

    def estimated_fragment_height(self, fragment: HistoryFragment) -> int:
        """Cheap O(1) height estimate in this frontend's unit so `prepare_rows` sizes each
        worker batch to `rows_needed` instead of over-rendering dozens of off-screen
        viewports before publishing. Zero means unknown (use the full wave cap)."""
        return 0

    def selection_height(self, fragment: HistoryFragment) -> int:
        """Row height counted while `prepare_rows` budgets a staged page's range. Frontends
        whose exact height is already computed off-thread (Textual) return `fragment_height`;
        frontends whose exact layout runs on the UI thread (Qt) override to return cached or
        estimated height without running synchronous `QTextDocument` layout before mount."""
        return self.fragment_height(fragment)

    @property
    @abstractmethod
    def measurable(self) -> bool:
        """Whether this destination has a width yet; before its first layout, nothing can
        be prepared for it."""

    @abstractmethod
    def unprepared(self, fragment: HistoryFragment) -> tuple[object, ...]:
        """The fragment as this destination will render it, when its rows at the current
        measure are not held yet; nothing when they are."""


class _DrawingStopped(Exception):
    """Unwind a source publication that no longer owns its drawing."""
