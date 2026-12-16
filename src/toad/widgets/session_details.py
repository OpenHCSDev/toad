"""The bar above a thread's composer: the thread over its status, opening on what it heads, its
recent messages and its delivery."""

from __future__ import annotations

from abc import abstractmethod

from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.transport.asked_questions import AskedQuestion
from agent_comms.transport.background_runs import BackgroundRun
from agent_comms.transport.tools.sidebar import BranchGroup
from agent_comms.ui_model.status import ThreadStatusModel
from toad.client.question_form import QuestionForm
from toad.navigation_context import NavigationScope
from toad.sidebar_contracts import ExpandableMemberRow
from toad.tone_paint import AlternatingTone, TonePaint
from toad.transcript_publication import TranscriptPresentation
from toad.widget_actions import Activates
from toad.widgets.keyed_rows import PlacedWidgetKeyedRows
from toad.widgets.selection import HoverSelection
from toad.widgets.sidebar_tree import Disclosure, PointerDetailedRow, TargetTree
from ui_theme.scheme import TurnBandColour
from textual.content import Content
from textual.reactive import var
from textual.widgets import Collapsible, Static
from textual.widgets.collapsible import CollapsibleTitle

from toad.client.line_blocks import LineRole
from toad.client.prompt_stack import SessionStatusTitle
from toad.native_style import (
    AutoHeight,
    AutoSidePadding,
    MutedAutoHeight,
    ScrollsVertically,
)
from toad.widgets.declared_disclosure import FlushCollapsible
from toad.client.branch_view import BranchView
from toad.client.menu_entry import MenuEntry
from toad.client.sidebar_lines import DetailedLine, MemberGroupLine
from toad.client.thread_branch import BranchGroupMember, BranchLine, BranchObservation
from toad.flash_host import FlashHost
from toad.widgets.channel_activity import ThreadChannel
from toad.widgets.comms_menu import ActionMenu
from toad.widgets.input_delivery import InputDeliveryBar
from toad.widgets.native_history import NativeHistory
from toad.widgets.observed_thread_activity import ObservedThreadActivity
from toad.client.session_history_details import SessionHistoryDetails
from textual._activation import ContextActivation
from textual.events import Click, Mount, Show, Unmount
from textual.geometry import Region
from textual import on


class BranchRow(BranchLine):
    """The rows the TUI's bar draws for a thread's branch."""

    @classmethod
    def for_node(cls, node: object, strip: BranchTree) -> BranchRow:
        return cls.drawn(node)

    @classmethod
    def drawn(cls, node: object) -> BranchRow:
        return cls(node)

    @classmethod
    def row_key(cls, node: object) -> str:
        """What names the row among the branch's rows."""
        raise NotImplementedError

    def present(self, node: object, tree: BranchTree) -> None:
        """Draw `node` as it is now."""
        raise NotImplementedError

    @classmethod
    def open_for(cls, node: object, tree: BranchTree) -> bool:
        """Whether what `node` holds is drawn under it."""
        return False


class BranchTextRow(ExpandableMemberRow, BranchRow, PointerDetailedRow, HoverSelection, AlternatingTone,
                    Activates, Static, can_focus=True):
    """A row that opens nothing in the workspace: a group, a run or a question."""

    def __init__(self, node: object) -> None:
        super().__init__("", markup=False)
        self.node = node
        self.line_detail = ""

    def detail(self) -> str:
        return self.line_detail

    def draw(self, title: Content, detail: str, tooltip: str = "") -> None:
        self.line_detail = detail
        self.tooltip = Content(tooltip) if tooltip else None
        self.update(self.with_detail(title), layout=False)

    def presentation_of(self, node: object, tree: BranchTree) -> tuple[Content, str] | tuple[Content, str, str]:
        raise NotImplementedError

    def present(self, node: object, tree: BranchTree) -> None:
        self.node = node
        self.draw(*self.presentation_of(node, tree))

    @property
    def tree(self) -> BranchTree:
        return self.query_ancestor(BranchTree)

    def activate(self) -> None:
        """A row with nothing to open."""

    def open_selected(self) -> None:
        self.activate()


class BranchGroupRow(BranchGroupMember, MemberGroupLine, BranchTextRow, shows=(BranchGroup,)):
    """One kind of thing the thread heads, over the members its group lists."""

    @classmethod
    def row_key(cls, node: BranchGroup) -> str:
        return node.label

    @classmethod
    def open_for(cls, node: BranchGroup, tree: BranchTree) -> bool:
        return tree.open_groups.get(node.label, bool(node.live))

    def presentation_of(self, node: BranchGroup, tree: BranchTree) -> tuple[Content, str]:
        badge = Disclosure.badge(self.app.colours, self.open_for(node, tree))
        return Content.assemble(badge, node.label), node.summary()

    @property
    def members_open(self) -> bool:
        return self.open_for(self.node, self.tree)

    def show_members(self, shown: bool) -> None:
        self.tree.open_groups[self.node.label] = shown
        self.tree.sync()

    def activate(self) -> None:
        self.toggle_members()

    def expand_members(self, expanded: bool) -> None:
        if self.members_open != expanded:
            self.toggle_members()


class RunRow(BranchTextRow, shows=(BackgroundRun,)):
    """A background run: its work over where it stands."""

    @classmethod
    def row_key(cls, node: BackgroundRun) -> str:
        return node.run_id

    def presentation_of(self, node: BackgroundRun, tree: BranchTree) -> tuple[Content, str, str]:
        return Content(node.work), node.state.summary, str(node.log)


class QuestionRow(BranchTextRow, shows=(AskedQuestion,)):
    """Something the thread asks the person: activating it opens the form it is answered in."""

    @classmethod
    def row_key(cls, node: AskedQuestion) -> str:
        return node.question_id

    def presentation_of(self, node: AskedQuestion, tree: BranchTree) -> tuple[Content, str]:
        return Content(f"? {QuestionForm.of(node.question).summary}"), "Asks you · Enter to answer"

    def activate(self) -> None:
        self.tree.strip.open_question(self.node)


class BranchFailureRow(BranchTextRow, shows=(BaseException,)):
    """Why the branch could not be read."""

    @classmethod
    def row_key(cls, node: BaseException) -> str:
        return "__branch_failure__"

    def presentation_of(self, node: BaseException, tree: BranchTree) -> tuple[Content, str, str]:
        return Content("What it runs could not be read"), str(node).partition("\n")[0], str(node)


class BranchMembers(PlacedWidgetKeyedRows[tuple[type, str]]):
    """The rows of one thread's branch, kept by kind and key through every redraw."""

    def __init__(self, tree: BranchTree) -> None:
        self.member_container = tree
        self.rows: dict[tuple[type, str], BranchRow] = {}
        self.shown: dict[tuple[type, str], tuple[object, int]] = {}

    def show(self, drawn: dict[tuple[type, str], tuple[object, int]]) -> None:
        self.shown = drawn
        self.reconcile_keys(drawn, changed=frozenset(drawn))

    def create_row(self, key: tuple[type, str]) -> BranchRow:
        node, depth = self.shown[key]
        row = key[0].for_node(node, self.member_container)
        row.styles.margin = (0, 0, 0, depth * self.member_container.member_indent)
        return row

    def update_row(self, key: tuple[type, str], row: BranchRow) -> None:
        if row.is_attached:
            self._present_row(key)
        else:
            self.member_container.call_later(self._present_row, key)

    def _present_row(self, key: tuple[type, str]) -> None:
        """Draw a row that is mounted: its ink and its tones are the app's."""
        if key in self.shown and key in self.rows:
            self.rows[key].present(self.shown[key][0], self.member_container)


class BranchTree(AutoHeight, TargetTree):
    """The branch of the thread its bar shows."""

    navigation_groups = ()

    def __init__(self, strip: BranchView) -> None:
        super().__init__()
        self.strip = strip
        self.members = BranchMembers(self)
        self.open_groups: dict[str, bool] = {}
        """The groups the reader opened or closed, by label."""

    @property
    def navigation_root(self):
        return self.strip.coordination.observation.observed().root

    def sync(self) -> None:
        if self.is_attached and not self.is_leaving:
            self.members.show(dict(self.drawn((*self.strip.branch, *self.strip.branch_failures), 0)))
            self.display = bool(self.members.rows)

    def drawn(self, nodes, depth: int):
        """Each shown node under its row's key, a group's members after it while it is open."""
        for node in nodes:
            line = BranchRow.showing(type(node).__mro__)
            if not line.shown_in(node, self):
                continue
            yield (line, line.row_key(node)), (node, depth)
            if line.open_for(node, self):
                yield from self.drawn(line.nodes(node), depth + 1)

    @property
    def rows(self) -> list[BranchRow]:
        return list(self.children)

    def rows_for_target(self, target):
        return ()

    @property
    def current_rows(self):
        return ()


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


class SessionDetailsContents(ScrollsVertically, AutoSidePadding, Collapsible.Contents):
    """What the bar discloses, bounded as the bar under a channel's composer is."""

    MAX_HEIGHT = "33vh"

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.max_height = self.MAX_HEIGHT


class SessionDetails(
    MutedAutoHeight,
    TonePaint,
    FlushCollapsible,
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
            owner_mode=context.owner_mode, project_path=context.project_path, name=self.row.name,
            settings_context=context.settings_context)
