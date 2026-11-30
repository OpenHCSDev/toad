"""The bar beside a thread's composer: the sidebar's own tree of lines, headed by the thread as
the bar beside a channel's composer is headed by the channel."""

from __future__ import annotations

import asyncio
from abc import abstractmethod

from agent_comms.acp_extension import TurnChangedUpdate
from agent_comms.messaging.channels import PersonalChannel
from agent_comms.registry.threads import Thread
from agent_comms.transport.asked_questions import AskedQuestion
from agent_comms.transport.background_runs import BackgroundRun
from agent_comms.transport.tools.sidebar import BranchGroup
from agent_comms.ui_model.delivery import DeliveryView
from agent_comms.ui_model.status import ThreadStatusModel
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.client.application import ClientApplication
from toad.client.bus_selection import BusListing
from toad.client.menu_entry import MenuEntry
from toad.client.prompt_stack import ReadsBusy, SessionStatusTitle
from toad.client.question_form import QuestionForm
from toad.client.session_history_details import SessionHistoryDetails
from toad.client.sidebar_lines import StripHeadLine
from toad.client.subscribers import CallbackSubscription
from toad.client.branch_view import BranchView
from toad.client.thread_branch import BranchLine, BranchObservation
from toad.navigation_target import channel_target
from toad.private_native_cursor import HiddenCursorStatus
from toad.qt.core_events import QtCoreObserver
from toad.qt.sidebar_tree import (
    ConversationRow,
    ConversationRows,
    GroupItem,
    HeldRowMenu,
    KeptLines,
    RowFittedTree,
    SidebarItem,
    ThreadLine,
    WavingItem,
)


class ThreadHeadLine(StripHeadLine, GroupItem, WavingItem):
    """The thread heading its bar: its name over its status, waving while it works. A held
    finger offers what the bar's view does with its thread."""

    key = "__thread__"

    def present(self, strip: ThreadStrip) -> None:
        self.busy = strip.read_busy()
        self.draw("", strip.head_name, strip.asked_line() or strip.status_line(), "\n".join(strip.row.lines))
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


class StripLine(BranchLine, SidebarItem, metaclass=PyQtWidgetMeta):
    """The lines a thread's bar draws for its branch."""


class PersonalChannelLine(StripLine, ConversationRow, shows=(PersonalChannel,)):
    """The thread's own channel: a tap opens the group chat with it and its subagents."""

    @classmethod
    def shown_in(cls, node: PersonalChannel, strip: ThreadStrip) -> bool:
        return strip.channel_observed(node.name)

    @classmethod
    def for_node(cls, node: PersonalChannel, strip: ThreadStrip) -> PersonalChannelLine:
        line = cls(channel_target(node.name))
        line.draw(strip.channel_badge(node.name), node.name, "Group chat with this thread and its subagents", node.name)
        return line


class BranchGroupLine(StripLine, GroupItem, shows=(BranchGroup,)):
    """One kind of thing the thread heads, over what of it is live and what has ended."""

    def __init__(self, node: BranchGroup) -> None:
        super().__init__()
        self.key = node.label
        self.has_live = bool(node.live)
        self.draw("", node.label, node.summary(), "")

    @classmethod
    def shown_in(cls, node: BranchGroup, strip: ThreadStrip) -> bool:
        return bool(node.live or node.ended_count)

    @classmethod
    def for_node(cls, node: BranchGroup, strip: ThreadStrip) -> BranchGroupLine:
        return cls(node)

    @classmethod
    def nodes(cls, node: BranchGroup) -> tuple[object, ...]:
        return (*node.live, *node.ended)

    def placed(self) -> None:
        super().placed()
        self.setExpanded(self.has_live)


class SubagentLine(StripLine, ThreadLine, shows=(Thread,)):
    """A thread working inside this one's turns: the sidebar's own thread line, which opens its
    direct message. The observed row says how it is doing, so one that the observation has not
    brought yet is drawn when it does."""

    @classmethod
    def shown_in(cls, node: Thread, strip: ThreadStrip) -> bool:
        return node.name in strip.thread_rows

    @classmethod
    def for_node(cls, node: Thread, strip: ThreadStrip) -> SubagentLine:
        app = strip.app
        return cls.of(node.name, strip.thread_rows[node.name], pinned=False,
                      action_status=app.thread_actions.pending.get(node.name),
                      counts=app.settings.sidebar.unread_counts)


class RunLine(StripLine, WavingItem, shows=(BackgroundRun,)):
    """A background run: its work over where it stands, waving while it runs."""

    def __init__(self, run: BackgroundRun) -> None:
        super().__init__()
        self.key = run.run_id
        self.busy = run.state.still_running()
        self.draw("", run.work, run.state.summary, str(run.log))

    @classmethod
    def for_node(cls, node: BackgroundRun, strip: ThreadStrip) -> RunLine:
        return cls(node)


class QuestionLine(StripLine, shows=(AskedQuestion,)):
    """Something the thread asks the person: a tap opens the form it is answered in."""

    def __init__(self, asked: AskedQuestion) -> None:
        super().__init__()
        self.asked = asked
        self.key = asked.question_id
        form = QuestionForm.of(asked.question)
        self.draw("?", form.summary, "Asks you · tap to answer", form.summary)

    @classmethod
    def for_node(cls, node: AskedQuestion, strip: ThreadStrip) -> QuestionLine:
        return cls(node)

    def activate(self, window: ClientApplication) -> None:
        self.treeWidget().open_question(self.asked)


class BranchFailureLine(SidebarItem):
    """Why the branch could not be read."""

    key = "__branch_failure__"

    def __init__(self, error: BaseException) -> None:
        super().__init__()
        self.draw("", "What it runs could not be read", str(error).partition("\n")[0], str(error))


class ThreadStrip(ReadsBusy, RowFittedTree, BranchView, SessionStatusTitle, QtCoreObserver,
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
        self.branch_observation = BranchObservation(self)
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

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.mount()
        self.branch_observation.invalidate()

    def mount(self) -> None:
        """Observe the bound thread once; Qt has no mount event, so the view calls this when it
        composes the bar (a hidden bar never gets a showEvent)."""
        if not self.is_mounted:
            self.is_mounted = self.is_attached = True
            self.observe_stores()
            self.start_observing()

    is_attached = False
    """Whether the bar is composed and observing: a read that answers after it left is dropped."""

    @property
    def form_view(self):
        return self.view

    @property
    def on_screen(self) -> bool:
        return self.isVisible()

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
        self.is_attached = False
        self.close_branch()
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
        StripLine.draw_nodes(self.branch, members, self)
        for error in self.branch_failures:
            members.keep(BranchFailureLine(error))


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
