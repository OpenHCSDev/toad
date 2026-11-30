"""The bar beside a thread's composer: the sidebar's own tree of lines, headed by the thread as
the bar beside a channel's composer is headed by the channel."""

from __future__ import annotations

import asyncio
from abc import abstractmethod

from agent_comms.acp_extension import TurnChangedUpdate
from agent_comms.ui_model.delivery import DeliveryView
from agent_comms.ui_model.status import ThreadStatusModel
from PySide6.QtWidgets import QWidget
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.client.application import ClientApplication
from toad.client.bus_selection import BusListing
from toad.client.menu_entry import MenuEntry
from toad.client.prompt_stack import ReadsBusy, SessionStatusTitle
from toad.client.session_history_details import SessionHistoryDetails
from toad.client.sidebar_lines import StripHeadLine
from toad.client.subscribers import CallbackSubscription
from toad.private_native_cursor import HiddenCursorStatus
from toad.qt.core_events import QtCoreObserver
from toad.qt.sidebar_tree import (
    ConversationRows,
    GroupItem,
    HeldRowMenu,
    KeptLines,
    RowFittedTree,
    SidebarItem,
    WavingItem,
)
from toad.status_thread import ObservedActivity


class ThreadHeadLine(StripHeadLine, GroupItem, WavingItem):
    """The thread heading its bar: its name over its status, waving while it works. A held
    finger offers what the bar's view does with its thread."""

    key = "__thread__"

    def present(self, strip: ThreadStrip) -> None:
        self.busy = strip.read_busy()
        self.draw("", strip.head_name, strip.status_line(), "\n".join(strip.row.lines))
        if self.treeWidget() is not None:
            self.follow_activity(self.busy)

    async def menu_entries_in(self, listing: BusListing) -> tuple[MenuEntry, ...]:
        return self.treeWidget().head_entries()


class StatusDetailLine(SidebarItem):
    """One further line of the thread's status, under its head."""

    def __init__(self, index: int, text: str) -> None:
        super().__init__()
        self.key = str(index)
        self.draw("", text, "", text)


class ThreadStrip(ReadsBusy, RowFittedTree, ObservedActivity, SessionStatusTitle, QtCoreObserver,
                  ConversationRows, metaclass=PyQtWidgetMeta):
    """A thread's bar: one head line and what it heads. The view's status thread binds the
    observed row into it; the bar is shown while the row has something to say or the view works,
    and its head's name waves while the view works."""

    # A Qt client has no private native cursor, so saved-history status is hidden and
    # `SessionHistoryDetails` reads only the coverage.
    status = HiddenCursorStatus
    display = HiddenCursorStatus.visible

    def __init__(self, view) -> None:
        self.view = view
        self.app: ClientApplication = view.app
        super().__init__(view.working, window=self.app)
        self.row = ThreadStatusModel.pending("")
        self.is_mounted = False
        self.head = ThreadHeadLine()
        self.held_menu = HeldRowMenu(self, self)
        self.bind_row_fitting()
        self.hide()

    @property
    def head_name(self) -> str:
        return self.row.name

    @abstractmethod
    def status_line(self) -> str:
        """The head's second row."""

    def row_changed(self) -> None:
        """The view works by the row the bar shows, so it syncs what shows that: this bar."""
        self.view.sync_working()

    def detail_lines(self) -> tuple[str, ...]:
        """The status beyond its first line, under the head."""
        return tuple(line for line in self.detail_text(self.row).split("\n") if line)

    def head_entries(self) -> tuple[MenuEntry, ...]:
        """What a held finger on the head offers."""
        return ()

    async def inspect(self) -> None:
        """A bar whose view has no session details has none to open."""

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.mount()

    def mount(self) -> None:
        """Observe the bound thread once; Qt has no mount event, so the view calls this when it
        composes the bar (a hidden bar never gets a showEvent)."""
        if not self.is_mounted:
            self.is_mounted = True
            self.start_observing()

    def show(self, row: ThreadStatusModel) -> None:  # type: ignore[override]
        self.row = row
        self.row_changed()

    closed = False
    """Whether the bar left its view: its lines stopped and nothing draws them again."""

    def close_activity(self) -> None:
        """A line that waves holds its place on the animation clock: it stops before Qt destroys
        it with the bar, and a turn that settles later does not start it again. The wave of a
        destroyed line raised inside the clock on every frame, which stopped every animation."""
        self.closed = True
        super().close_activity()
        self.retire_all()

    def sync(self) -> None:
        if not self.closed:
            self.refresh_summary()

    def refresh_summary(self) -> None:
        shown = self.shown(self.row) or self.read_busy()
        if shown:
            self.redraw(self.draw_lines)
            self.fit_rows()
        self.setVisible(shown)

    def draw_lines(self, top: KeptLines) -> None:
        with top.group(self.head) as members:
            self.draw_members(members)
        self.head.present(self)

    def draw_members(self, members: KeptLines) -> None:
        for index, text in enumerate(self.detail_lines()):
            members.keep(StatusDetailLine(index, text))


class OperationalThreadStrip(ThreadStrip):
    """The bar of a view that operates its thread, as Textual's `OperationalSessionDetails`: its
    status is joined by saved history, and its turns and session details are the view's."""

    def __init__(self, view) -> None:
        self.history_details = SessionHistoryDetails(view.transcript, self)
        super().__init__(view)

    @property
    def head_name(self) -> str:
        return self.row.name or self.view.composer_label

    def mount(self) -> None:
        if not self.is_mounted:
            self.observe_core_callback(
                self.coordination.events, TurnChangedUpdate, self.turn_changed, factory=CallbackSubscription)
        super().mount()

    def turn_changed(self, event: TurnChangedUpdate) -> None:
        self.view.turns.bound()

    def row_changed(self) -> None:
        super().row_changed()
        self.view.present_thread_status()

    def status_line(self) -> str:
        return self.summary_title(self.row, self.history_details.summary, DeliveryView())

    def head_entries(self) -> tuple[MenuEntry, ...]:
        return (MenuEntry(self.inspect_label, lambda: asyncio.ensure_future(self.inspect())),)

    async def inspect(self) -> None:
        self.view.inspect_session()

    def overview(self) -> str:
        return self.history_details.overview(self.row.lines)


class PeerThreadStrip(ThreadStrip):
    """A direct message's peer, as Textual's `ConversationSessionDetails`."""

    def status_line(self) -> str:
        return " · ".join(self.row.summary)
