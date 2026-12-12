"""The bar above a thread's composer: the thread over its status, opening on what it heads, its
recent messages and its delivery."""

from __future__ import annotations

from abc import abstractmethod

from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.ui_model.status import ThreadStatusModel
from toad.navigation_context import NavigationScope
from toad.tone_paint import TonePaint
from toad.transcript_publication import TranscriptPresentation
from ui_theme.scheme import TurnBandColour
from textual.content import Content
from textual.reactive import var
from textual.widgets import Collapsible, Static
from textual.widgets.collapsible import CollapsibleTitle

from toad.client.line_blocks import LineRole
from toad.client.prompt_stack import SessionStatusTitle
from toad.native_style import (
    AutoHeight,
    Borderless,
    MutedText,
    NoMargin,
    NoPadding,
    ScrollsVertically,
    SidePadding,
)
from toad.client.branch_view import BranchView
from toad.client.menu_entry import MenuEntry
from toad.client.sidebar_lines import DetailedLine
from toad.client.thread_branch import BranchObservation
from toad.flash_host import FlashHost
from toad.widgets.channel_activity import ThreadChannel
from toad.widgets.comms_menu import ActionMenu
from toad.widgets.thread_branch import BranchTree
from toad.widgets.input_delivery import InputDeliveryBar
from toad.widgets.native_history import NativeHistory
from toad.widgets.observed_thread_activity import ObservedThreadActivity
from toad.client.session_history_details import SessionHistoryDetails
from textual._activation import ContextActivation
from textual.events import Click, Mount, Show, Unmount
from textual.geometry import Region
from textual import on


class StripTitle(ContextActivation, CollapsibleTitle):
    """The thread heading its bar, over its status: a right click offers what its view does with it."""

    def context_activation(self, offset) -> None:
        strip = self.query_ancestor(SessionDetails)
        entries = strip.head_entries()
        if entries:
            ActionMenu.offer(self.screen, Region.from_offset(offset, (0, 0)), strip.head_name, entries)

    @on(Click)
    def offer_menu(self, event: Click) -> None:
        """A right click opens the menu instead of the base's toggle."""
        if event.button == 3:
            event.prevent_default()
            event.stop()
            self.context_activation(event.screen_offset)


class SessionDetailsContents(
    ScrollsVertically,
    AutoHeight,
    SidePadding,
    Collapsible.Contents,
):
    """What the bar discloses, bounded as the bar under a channel's composer is."""

    MAX_HEIGHT = "33vh"

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.max_height = self.MAX_HEIGHT


class SessionDetails(
    Borderless,
    MutedText,
    AutoHeight,
    NoPadding,
    NoMargin,
    TonePaint,
    Collapsible,
    BranchView,
    ObservedThreadActivity,
    SessionStatusTitle,
):
    """The observed-thread capability and disclosure share one status view.

    Core owns status for an observed thread, native or CLI. A standalone ACP
    peer has only its local turn's status. Native turn permissions and
    settlement remain independent of this observed-thread presentation.
    """

    tone = TurnBandColour
    DEFAULT_ID = "session-details"
    _title: CollapsibleTitle
    overview_text: var[str] = var("")
    Contents = SessionDetailsContents

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        # The disclosure owns its title: the thread over its status.
        title = self._title.styles
        title.width = "1fr"
        title.height = 2
        title.padding = (0, 1)
        title.text_wrap = "nowrap"
        title.text_overflow = "ellipsis"

    def __init__(
        self, *,
        history: NativeHistory, delivery: InputDeliveryBar,
        transcript: TranscriptPresentation | None = None,
    ) -> None:
        self.history = history
        self.history_details = SessionHistoryDetails(transcript, history)
        self.delivery = delivery
        self.notifications = Static("", markup=False)
        self.branch_tree = BranchTree(self)
        self.thread_channel = ThreadChannel(self)
        self.branch_observation = BranchObservation(self)
        super().__init__(
            self.notifications, self.branch_tree, self.thread_channel, history, delivery,
            title="", collapsed=True, id=self.DEFAULT_ID,
        )
        self._title: StripTitle = StripTitle(
            label=self._title.label, collapsed_symbol=self._title.collapsed_symbol,
            expanded_symbol=self._title.expanded_symbol, collapsed=self.collapsed)

    def status_source(self) -> ThreadStatusModel:
        return self.row

    @property
    def form_view(self):
        return self.query_ancestor(FlashHost)

    @property
    def on_screen(self) -> bool:
        return self.is_attached and self.screen.is_current

    def sync(self) -> None:
        if self.is_attached and not self.is_leaving:
            self._refresh_summary()
            self.branch_tree.sync()
            self.thread_channel.scope_changed()

    @on(Show)
    def on_show(self) -> None:
        self.branch_observation.invalidate()

    @on(Unmount)
    def on_unmount(self) -> None:
        self.close_branch()

    @property
    def title_role(self) -> type[LineRole]:
        return self.title_role_for(self.status_source(), self.history.status)

    @on(Mount)
    def on_mount(self) -> None:
        super().on_mount()
        self.observe_stores()
        self.watch(self.history, "status", self._refresh_summary)
        self.watch(self.delivery, "delivery", self._refresh_summary)
        self._refresh_summary()

    def activity_changed(self) -> None:
        self._refresh_summary()
        super().activity_changed()

    def notify_style_update(self) -> None:
        super().notify_style_update()
        if self.is_mounted:
            self._refresh_summary()

    def _refresh_summary(self, *_args) -> None:
        row = self.status_source()
        title = self.summary_title(row, self.history_details.summary, self.delivery.delivery)
        detail = self.detail_text(row)
        self.notifications.update(detail)
        self.notifications.display = bool(detail)
        status = DetailedLine.detail_text(self.asked_line() or title)
        label = Content.assemble(self.head_name, "\n", Content.styled(
            status, self.app.colours.style(self.title_role)))
        # Native Content compares text and spans; no last-title/status mirror.
        if not Content.from_text(self.title, markup=False).is_same(label):
            self.title = label
        self.overview_text = self.history_details.overview(row.lines)
        self.display = self.shown(row)

    def sync_turn(self) -> None:
        self._refresh_summary()


class HeadActionSessionDetails(SessionDetails):
    """A session details bar whose head menu runs one async action."""

    @property
    @abstractmethod
    def head_action_label(self) -> str: ...

    @abstractmethod
    async def run_head_action(self) -> None: ...

    def head_entries(self) -> tuple[MenuEntry, ...]:
        return (MenuEntry(self.head_action_label, lambda: self.run_worker(self.run_head_action())),)


class OperationalSessionDetails(HeadActionSessionDetails):
    """The agent's status source is available before its disclosure is mounted."""

    def __init__(self, conversation, **kwargs) -> None:
        self.conversation = conversation
        super().__init__(**kwargs)

    @property
    def form_view(self):
        return self.conversation

    @property
    def head_action_label(self) -> str:
        return self.inspect_label

    async def run_head_action(self) -> None:
        await self.conversation.inspect_session()

    def status_source(self) -> ThreadStatusModel:
        return self.conversation.operational_sources.status_row(self.conversation)


class ConversationSessionDetails(HeadActionSessionDetails):
    """A direct message's peer: its head's menu opens its thread."""

    DEFAULT_ID = None

    def __init__(self, peer: ThreadIncarnation) -> None:
        self.peer = peer
        super().__init__(history=NativeHistory(), delivery=InputDeliveryBar())

    @property
    def head_action_label(self) -> str:
        return "Open thread"

    async def run_head_action(self) -> None:
        context = self.query_ancestor(NavigationScope).navigation_owner.navigation_context
        await self.app.thread_navigation.open_named(
            owner_mode=context.owner_mode, project_path=context.project_path, name=self.head_name,
            settings_context=context.settings_context)
