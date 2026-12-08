"""Qt conversation history pager adapter, read marking, notifications, and async source task tracking."""

from __future__ import annotations

import asyncio
from abc import ABC
from collections import deque
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import cached_property, partial

from PySide6.QtCore import QTimer
from toad.client.fragments import HistoryFragment, Shown
from toad.client.history import ReadMarkedHistory
from toad.client.history_notifications import (
    OneHistoryNotifications,
    SourceNotifications,
)
from toad.client.history_pager import ConversationPager, DrawsBusMessages, NativePager
from toad.client.history_preparation import HistorySourceSnapshot
from toad.client.paging_window import PagingWindow
from toad.client.pending import AwaitsFirstPage
from toad.client.prepared_page import PreparedTranscriptPage
from toad.client.prepared_pages import ClosedHistory
from toad.client.presentation_budget import PresentationBudget
from toad.client.reader_position import FragmentLocation, ReaderPage
from toad.client.row_preparation import MeasuresFragments
from toad.core.link_context_changed import CoreEventStream
from toad.no_worker import NoTask
from toad.qt.float_layer import QtFloatLayer
from toad.transcript_filter import DrawnFilter, FilterState


class QtPage(ReaderPage):
    """One prepared page, drawn as the rows of the fragments in its range that its history
    shows. The rows themselves live in the window's model, read from the pages."""

    rows_measured = True

    def __init__(self, prepared: PreparedTranscriptPage, history: QtConversationHistory) -> None:
        self.prepared = prepared
        self.history = history
        self.display = False
        self._shown: tuple[HistoryFragment, ...] | None = None
        prepared.configure(batch_size=PresentationBudget.batch_items)

    @classmethod
    def drawn_for(cls, owner: QtConversationHistory, prepared: PreparedTranscriptPage) -> QtPage:
        return cls(prepared, owner)

    @property
    def shown_fragments(self) -> tuple[HistoryFragment, ...]:
        shown = self._shown
        if shown is None:
            selected = self.history.selected_categories
            shown = tuple(fragment for fragment in self.prepared.fragments_in_range if fragment.shown_in(selected))
            self._shown = shown
        return shown

    @property
    def line_count(self) -> int:
        """The pixels this page's rows take in the window."""
        return sum(self.history.fragment_height(fragment) for fragment in self.shown_fragments)

    def range_changed(self) -> None:
        self._shown = None
        self.history.window.committed_pages_changed()

    def set_categories(self, selected) -> None:
        """A filter change: the history's selection decides which rows show."""
        self._shown = None
        self.range_changed()

    def remove(self) -> None:
        """An evicted page's rows go with the next row reset."""
        self._shown = None
        self.display = False

    def drawn_height(self, fragment: HistoryFragment) -> int:
        return self.history.fragment_height(fragment)

    @property
    def visible_categories(self):
        """The categories this page shows: Qt filters a history's pages together."""
        return self.history.selected_categories

    def fragment_row(self, key, block: int) -> FragmentLocation:
        return self.history.window.fragment_location(key)


class SourceTask(asyncio.Task):
    """Source work running on the Qt event loop; the pager's states join it with wait()."""

    async def wait(self) -> None:
        await asyncio.gather(self, return_exceptions=True)


class TaskGroupKey(ABC):
    """Optional group key under which a conversation worker task was tracked."""

    def clear_group_task(self, task: SourceTask, owner: QtConversationHistory) -> None:
        pass

    @classmethod
    def from_optional(cls, value: str | None) -> TaskGroupKey:
        return AbsentTaskGroupKey() if value is None else HeldTaskGroupKey(value)


@dataclass(frozen=True)
class AbsentTaskGroupKey(TaskGroupKey):
    """Absent `TaskGroupKey` carrying no value."""


@dataclass(frozen=True)
class HeldTaskGroupKey(TaskGroupKey):
    """Held `TaskGroupKey` carrying its present value."""

    value: str

    def clear_group_task(self, task: SourceTask, owner: QtConversationHistory) -> None:
        if owner._grouped_tasks.get(self.value) is task:
            del owner._grouped_tasks[self.value]


class QtConversationHistory(DrawsBusMessages, SourceNotifications, ReadMarkedHistory, ConversationPager,
                            MeasuresFragments, NativePager):
    """A wire conversation's pages, read marks and message statuses in a Qt window: the
    shared pager, read marking and notifications, answering their hooks with the window's
    rows and the Qt event loop."""

    # A restricted category selection is drawn from the pages already held: each page shows
    # only its selected categories' rows, so no projection is read or mounted.
    restricted_filter = DrawnFilter

    page_view_type = QtPage
    newer = None
    """Where a page mounted at the newer end goes: Qt rows have no edge widget."""

    def __init__(self, window: PagingWindow, view, app) -> None:
        self._window = window
        self.view = view
        self.notification_view = view
        self.app = app
        self.attached = True
        self.lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        self._grouped_tasks: dict[str, SourceTask] = {}
        self._read_task: asyncio.Task | NoTask = NoTask()
        self._after_refresh_callbacks: deque[tuple[Callable, tuple[object, ...]]] = deque()
        self._after_refresh_timer = QTimer(window)
        self._after_refresh_timer.setSingleShot(True)
        self._after_refresh_timer.setInterval(0)
        self._after_refresh_timer.timeout.connect(self._flush_after_refresh)
        prepared = self.empty_page()
        super().__init__(source_state=self.initial_state(view),
                         page_source=self._initial_page_source(prepared, app))
        self.budget = self.DEFAULT_BUDGET
        self._fragment_budget = self.budget.max_items
        self.pages = deque([QtPage(prepared, self)])
        self.filter = FilterState.for_selection(self)
        window.history = self
        # A failed read raises through the loop's exception handler, never into a dropped task.
        self.run_worker(partial(window.acquire_links, app)).add_done_callback(
            lambda task: task.cancelled() or task.result())

    def _initial_page_source(self, prepared, app):
        """The page source this history binds at construction. `QtConversationHistory`
        starts closed — the shared pager replaces this through `initialize_source` when a
        wire source lands. Overridden by `QtTranscriptHistory` to bind a `SavedTranscript`
        over the view's `TranscriptPresentation`, so tool-call/sent/chunk events feed the
        history without waiting for a wire bind that never arrives on the ACP tab."""
        return ClosedHistory(prepared.page.after, app.preparation)

    # Where the pager draws

    @property
    def window(self) -> PagingWindow:
        return self._window

    @property
    def is_attached(self) -> bool:
        return self.attached

    @property
    def is_leaving(self) -> bool:
        return not self.attached

    def apply_filter(self) -> None:
        """A category toggle changed the view's selection: draw the shown rows again."""
        self.window.show_pages()

    @property
    def can_draw_on_screen(self) -> bool:
        return self.state.can_draw and self.window.presenting

    def source_snapshot(self) -> HistorySourceSnapshot:
        return HistorySourceSnapshot(self._generation, self.window, self.window, self.source_identity)

    def request_preparation(self) -> None:
        self.window.request_preparation()

    def prepare_visible_pages(self) -> None:
        """Qt rows lay themselves out where drawn: no page holds committed geometry."""

    def visible_fragments(self) -> tuple[HistoryFragment, ...]:
        return self.window.visible_fragments()

    @property
    def draws_rows(self) -> bool:
        """Whether any loaded page shows at least one non-empty row — O(1) over
        `shown_fragments`, avoiding `page.line_count` -> `fragment_height` ->
        `QTextDocument.setHtml` on every scroll frame."""
        return any(fragment.has_blocks for page in self.pages for fragment in page.shown_fragments)

    def fragment_height(self, fragment: HistoryFragment) -> int:
        return self.window.fragment_height(fragment)

    def estimated_fragment_height(self, fragment: HistoryFragment) -> int:
        return self.window.estimated_fragment_height(fragment)

    @property
    def measurable(self) -> bool:
        """Not laid out yet: the first paint prepares its rows at the real width."""
        return self.window.has_viewport_width

    def unprepared(self, fragment: HistoryFragment) -> tuple[object, ...]:
        """The fragment's row at the window's width and font, unless the delegate holds it."""
        return self.window.unprepared_row(fragment)

    async def render_rows(self, waiting):
        return await self.window.rows.render_rows(waiting)

    def hold_row(self, waiting, row) -> None:
        self.window.rows.hold_row(waiting, row)

    def apply_shown(self, changes: list[tuple[HistoryFragment, Shown]]) -> None:
        """Apply a status or collapse/expand change synchronously. Height-preserving status
        updates (e.g. `UncheckedNotifications -> CheckedNotifications`) swap the clipped footer
        inline without re-laying out or re-rendering body HTML; structural toggles lay out in one
        frame on the warm renderer."""
        status_updates: list[tuple[HistoryFragment, Shown]] = []
        layout_changed: list[HistoryFragment] = []
        for fragment, shown in changes:
            previous = fragment.shown
            if not fragment.request_show(shown):
                continue
            if shown.preserves_height_from(previous):
                status_updates.append((fragment, previous))
            else:
                layout_changed.append(fragment)
        if status_updates:
            self.window.apply_status_updates(status_updates)
        if layout_changed:
            changed = tuple(layout_changed)
            self.window.model_rows.changed(changed)
            if self.window.prepare_changed_fragments(changed):
                self.window.rows_changed()
            else:
                self.repaint(continuing=changed)

    async def _show(self, changes: list[tuple[HistoryFragment, Shown]]) -> None:
        self.apply_shown(changes)

    def repaint(self, fragments: tuple[HistoryFragment, ...] = (), *, continuing=()) -> None:
        """Repaint only the rows the pager named. The shared contract already says which
        fragments changed; dropping that and calling viewport().update() repaints every
        visible row on every clock tick, so the message header flickered under scroll."""
        window = self.window
        model_rows = window.model_rows
        if fragments and window.isVisible():
            # Unified arrival entry point (`AnimatesArrivals`): bus messages, tool calls,
            # thinking traces, drafts, and live blocks share one fade + glide coordinator.
            window.arrive_fragments(fragments, live=False)
        for fragment in (*fragments, *continuing):
            row = model_rows.row_of(fragment.key)
            if row >= 0:
                window.update_row(row)

    def _update_edges(self) -> None:
        """Older and newer rows load as the reader nears an edge: Qt shows no edge controls."""

    async def mount(self, view: QtPage, *, before) -> None:
        """A page's rows join the window when its publication resets them."""

    async def remove_children(self, pages) -> None:
        """Retired pages' rows go with the publication's row reset."""

    def call_after_refresh(self, callback: Callable, *arguments: object) -> None:
        """Schedule `callback` on the next Qt event-loop turn using one reusable `QTimer`
        instead of allocating per-call `QTimer.singleShot` objects during scroll."""
        if self.window.widget_gone:
            return
        self._after_refresh_callbacks.append((callback, arguments))
        if not self._after_refresh_timer.isActive():
            self._after_refresh_timer.start()

    def _flush_after_refresh(self) -> None:
        if self.window.widget_gone:
            self._after_refresh_callbacks.clear()
            return
        pending = tuple(self._after_refresh_callbacks)
        self._after_refresh_callbacks.clear()
        for callback, arguments in pending:
            callback(*arguments)

    def publish_core(self, event: object) -> None:
        """The view hears what its history publishes, through the handlers the shared view
        classes declare (`BoundViewHost`, `WireView`), as Textual's pump carries it up from
        the history widget. (This was empty, "no Qt listener waits on a history's source
        work": a Qt thread never retried the publication that had waited for that work, and
        a Qt channel never reconciled an observation that arrived during it.)"""
        self.core_publications.publish(event)

    @cached_property
    def core_publications(self) -> CoreEventStream:
        """This history's own publications, which its view hears whole: Textual's history
        widget holds the same stream and its pump carries each event up to the view."""
        stream = CoreEventStream(self)
        self.view.subscribe_core(stream)
        return stream

    # Running source work on the Qt event loop

    def run_worker(
        self,
        work: Callable[[], Awaitable[object]],
        *,
        group: str | None = None,
        exclusive: bool = False,
        **_options: object,
    ) -> SourceTask:
        if exclusive and group is not None and (running := self._grouped_tasks.get(group)) is not None:
            running.cancel()
        task = SourceTask(work(), loop=asyncio.get_event_loop())
        self._tasks.add(task)
        if group is not None:
            self._grouped_tasks[group] = task
        task.add_done_callback(partial(self._worker_done, TaskGroupKey.from_optional(group)))
        return task

    def _worker_done(self, group: TaskGroupKey, task: SourceTask) -> None:
        self._tasks.discard(task)
        group.clear_group_task(task, self)

    def cancel_work(self) -> list:
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        return tasks

    def joined(self, workers: list) -> Awaitable[None]:
        return asyncio.ensure_future(asyncio.gather(*workers, return_exceptions=True))

    # Read marking

    def read_running(self) -> bool:
        return not self._read_task.done()

    def start_read(self, work: Awaitable[None]) -> asyncio.Task:
        self._read_task = asyncio.ensure_future(work)
        return self._read_task

    def read_postponed(self, error: Exception) -> None:
        """Core held the acknowledgement; the next painted frame tries again."""

    def withdraw_view(self) -> None:
        self.view.hide()

    def close(self) -> None:
        self.attached = False
        super().close()
        # Rows still rendering in the workers must not land in a delegate Qt is about to
        # delete (`cleanup` stops and joins them; it ran for no history, so a render that
        # finished after its tab closed raised "QTimer already deleted" into the loop).
        self.window.rows.cleanup()


class QtWireHistory(AwaitsFirstPage, QtConversationHistory):
    """A channel or direct conversation's history, as Textual's `WireHistory`: until its
    first page is drawn the reader is told it is loading, floating over the window so
    nothing moves when it goes."""

    def __init__(self, window: PagingWindow, view, app) -> None:
        super().__init__(window, view, app)
        self.waiting = QtFloatLayer(
            app.theme.color_scheme, app.renderer, app.animation_clock, window)
        QTimer.singleShot(int(self.waiting.pending_delay * 1000), self.waiting, self.show_first_page)

    def show_first_page(self) -> None:
        if self.undrawn:
            self.waiting.show_pending(self.first_page)

    def first_page_drawn(self) -> None:
        self.waiting.clear_pending(self.first_page)


class QtHistoryNotifications(OneHistoryNotifications):
    """Every Qt view that draws a `QtConversationHistory` (a wire tab, a mailbox, an ACP
    transcript) on the Qt event loop, so a sent message's status and "N read" line resolve."""

    notification_work = NoTask()
    _notifications_timer: QTimer | None = None

    def report_queue_evidence(self) -> None:
        """New queue evidence repaints the composer's queue rows, as Textual's
        `Conversation.queue_evidence_changed` does through its submissions. Skip scheduling
        a composer sync when there is neither queue evidence nor an active send."""
        if self.submissions.queue_evidence is not None or self.submissions.active:
            self.submissions.publish_pending()

    def run_notification_work(self, work: Awaitable[None]) -> None:
        self.notification_work.cancel()
        self.notification_work = asyncio.ensure_future(work)

    def check_notifications_after_refresh(self) -> None:
        timer = self._notifications_timer
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(0)
            timer.timeout.connect(self.check_notifications)
            self._notifications_timer = timer
        if not timer.isActive():
            timer.start()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.check_notifications_after_refresh()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        super().hideEvent(event)
        self.app.coordination_access.stop_notifications(self)
