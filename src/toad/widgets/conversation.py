from __future__ import annotations

import asyncio
import io
import os.path
import shlex
from abc import abstractmethod
from contextlib import AsyncExitStack
from dataclasses import dataclass
from functools import cached_property, partial
from weakref import ReferenceType, ref

from agent_comms.coordination.errors import Refused
from agent_comms.transcript.transcript_drafts import NoDraft
from agent_comms.transcript.transcript_wire import TranscriptReadIdentity
from live_surfaces.terminal.ansi import TerminalState
from textual._measurement import INDEPENDENT_HEIGHT, height_dependency
from textual._paint_state import PaintState
from textual.binding import BindingsMap, ModeBinding
from textual.containers import VerticalScroll
from textual.css.native import Keyword, NativeDeclaration, Percent, Variable
from textual.css.styles import Styles
from textual.events import Blur, Click, Mount
from textual.highlight import highlight
from textual.layouts.horizontal import HorizontalLayout
from textual.message import Message
from textual.style import Style
from textual.text_format import TextFormat
from textual.visual import RenderOptions, Visual
from textual.widgets import Button, ListItem, ListView, Static
from toad.acp.agent_controller import AgentController, ProcessTaskRunner
from toad.acp.permission_controller import PermissionRequest
from toad.acp.terminal_controller import TerminalController
from toad.app_node import ToadNode
from toad.client.agent_activity import thinking_line_blocks
from toad.client.agent_bound import AgentBoundConversation
from toad.client.block_claim import CommitBarrier
from toad.client.block_menu import BlockMenu
from toad.client.goal_mentions import GoalEditorMentions, GoalMentionRead
from toad.client.prompt_stack import ReadsBusy, SweepEffect
from toad.client.queue_inspection import QueueInspectionOwner
from toad.client.transcript_fragments import FragmentPlan
from toad.core.input_events import UserInputSubmitted
from toad.core.projection import MroProjection
from toad.entry_placement import ChronologicalEntry
from toad.frame_presentation import AnimatedContent
from toad.message_rows import LiveMessageClock, MessageClock, RouteHeader
from toad.permission_presentation import (
    DialogPermissionPresentation,
    DiffPermissionPresentation,
    InlinePermissionPresentation,
)
from toad.publication_work import PublicationWork
from toad.screens.goal_details import GoalDetails
from toad.screens.keymap import ThreeRowMaxHeight
from toad.screens.modal import (
    CoreEventDismissibleScreen,
    ModalPanel,
    ModalScreen,
    SurfacePanel,
)
from toad.screens.permissions import PermissionReview
from toad.screens.source_modal import SourceModal
from toad.setting_widget import SettingVisibility
from toad.shell_output import ShellCommandOutput, ShellOutput, ShellTerminalOutput
from toad.surface_binding import ViewSurfaceBinding
from toad.terminal_execution import TerminalExecution
from toad.textual_colours import BlockInk, FullInk
from toad.tone_paint import UntintedTonePaint
from toad.tool_output import ToolOutput, ToolOutputPart, decode_content
from toad.widget_contracts import TakesInputContract
from toad.widgets.acting_button import (
    ActingButton,
    ConfirmButton,
    Confirms,
    DismissButton,
)
from toad.widgets.channel_prompt import MentionPrompt
from toad.widgets.line_markdown import LineMarkdown
from toad.widgets.linked_rows import AutoReferenceRendering, LinkedRows
from toad.widgets.non_selectable_label import NonSelectableLabel
from toad.widgets.outgoing_message import OutgoingMessage
from toad.widgets.selection import AnimatedStatic
from toad.widgets.provider_login import TextualProviderLoginPresentation
from operator import attrgetter
from pathlib import Path
from time import monotonic, time
from typing import Callable, ClassVar, Iterable, Self

import platformdirs
from acp import schema as acp_protocol
from agent_comms.execution.acp_extension import McpClientAcknowledgementUpdate
from agent_comms.execution.transcript_sources import DraftFold, TranscriptCursor
from agent_comms.planning.goal_presentation import (
    GoalExecutionControls,
    IdleGoalExecution,
)
from agent_comms.planning.goals import Goal, NoGoal
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.registry.thread_presentation import (
    NoThreadPresentation,
    ThreadPresentation,
)
from agent_comms.ui_model.delivery import DeliveryView
from agent_comms.ui_model.goal import GoalDisplay
from agent_comms.ui_model.message_category import (
    AgentActivityBoundary,
    MessageCategory,
    OtherCategory,
    ThinkingCategory,
    UserCategory,
    all_categories,
)
from metaclass_registry.mro_dispatch import handles

from toad.client.fragment_parts import FragmentKey
from toad.client.view_binding_protocols import BoundViewHost
from toad.client.session_sources import SourcedConversation
from toad.core.link_context_changed import (
    CoreEventStream,
    LinkContextChanged,
    Publication,
)
from rich.console import Console
from rich.segment import Segment
from toad.widgets.tool_call import ToolCall
from toad.widgets.tool_content import ToolContent
from toad.widgets.transcript_fragments import (
    TEXTUAL_FRAGMENT_CLASSES,
    DraftBlocksRenderTask,
)
from toad.widgets.transcript_lines import (
    AcquiredRows,
    BlockLines,
    LinePreparation,
    NoRows,
    NoStyledLines,
    RowAcquisition,
    TranscriptLinesBatchRenderTask,
)
from toad.worker_group import InputHistoryRecord, WorkerGroup
from toad.settings_schema import SETTINGS
from toad.widgets.conversation_chrome import (
    BackToBottom,
    ContentsGrid,
    ConversationContents,
    JumpBar,
    Loading,
    PromptStack,
)

from formbridge.key_declarations import KeyInvocation, KeymapClaim, TextEntryMode
from textual import containers, events, getters, on, work
from textual._files import generate_datetime_filename
from textual.app import ComposeResult
from textual.await_complete import AwaitComplete
from textual.content import Content
from textual.css.query import NoMatches
from textual.document._editing import EditingMode
from textual.dom import DOMNode
from textual.geometry import Offset, Region, Size
from textual.reactive import Required, reactive, var
from textual.strip import Strip
from textual.widget import Widget
from toad.column_layout import ColumnLayout
from ui_theme.effects import CURSOR_BLINK, Mix, Ribbon
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    ErrorColour,
    ForegroundColour,
    PrimaryColour,
)

from toad import about, messages, paths
from toad.acp.attachment_presentation import CursorPresentation
from toad.agent_binding import AgentConnection, AgentSessionControl, NoAgentConnection
from toad.answer import Answer
from toad.block_navigation import (
    AbsentEntry,
    BlockCursor,
    CategorizedBlockGroup,
    CategorizedConversationBlock,
    ContentNavigation,
    ConversationBlock,
    ConversationEntry,
    ConversationSurface,
    CursorDirection,
    SeparatedBlock,
)
from toad.client.session_sources import SessionSources
from toad.category_filter import CategoryFilterView
from toad.command_catalog import AddressesItsThread, ReadsCommandCatalog
from toad.client.model_selection import ThreadModelPicking, ThreadModelState
from toad.widgets.comms_command_dialog import ThreadModelChoiceDialog, ThreadModelPicker
from toad.command_target_scope import CommandTargetScope
from toad.conversation_actions import ConversationAction, WindowAction
from toad.conversation_comms_handlers import ConversationCommsHandlers
from toad.conversation_submission import ConversationSubmissions
from toad.conversation_turn import ConversationTurn, TurnOwner
from toad.core import events as core_events, input_events, session_requests
from toad.core.configuration_events import ChangeConfiguration, ChangeModel
from toad.core.events import AgentFail, AgentReady
from toad.core.preference_events import PreferenceChanged
from toad.core.source_events import CurrentWorkingDirectoryChanged
from toad.core_event_carrier import CoreEventMessage, CoreEventReceiver
from toad.goal_controls import GoalControlsSession, GoalHistoryPage, GoalSource
from toad.goal_view import GoalView
from toad.input_history import InputHistories
from toad.launch_binding import AgentBinding, AgentConversation, NoAgent
from toad.layout_preferences import FollowsLayoutPreferences
from toad.client.line_blocks import LineBlock, LineLink, MessageBody, UserRole
from toad.live_output import LiveOutput
from toad.menus import (
    CopyThinkingCommand,
    FocusBlockCommand,
    InterruptCommand,
    MenuCommand,
    MenuConversation,
    MenuOwner,
)
from toad.messages import QueueEvidenceOwner
from toad.native_style import (
    AutoHeight,
    AutoHorizontalGroup,
    AutoSpaced,
    AutoSpacedBelow,
    Bold,
    DismissibleOverlay,
    FillAutoHeight,
    FillWidth,
    FullWidth,
    MutedStatic,
    OneRow,
    PrimaryText,
    RightMargin,
    RightPadding,
    SidePadding,
    SpacedTerminalBlock,
    StableGutter,
    TransparentBackground,
)
from toad.navigation_context import NavigationScope
from toad.private_native_cursor import CursorStatus, HiddenCursorStatus
from toad.client.resource_release import AsyncResourceRelease
from toad.session_observation import (
    GoalObservation,
    InputDeliveryObservation,
    SessionObservation,
)
from toad.session_scope import SessionScope
from toad.thread_identity import SessionIdentity
from toad.client.commands import AgentConversationCommands
from toad.screens.team import TeamPage
from toad.transcript_publication import (
    BoundView,
    TranscriptPresentation,
    ViewBinding,
)
from toad.transcript_scope import TranscriptScope, TranscriptView
from toad.view_actions import ShowsLatestJumpBar
from toad.workspace_frame import WorkspaceHosted
from toad.widgets.presentation_window import protected_presentations
from toad.client.history_state import LiveTranscript
from toad.screens.session_view import SessionView
from textual.worker import WorkerCancelled, get_current_worker
from toad.widgets.comms_menu import ContextMenu
from toad.widgets.flash import Flash
from toad.widgets.goal_bar import GoalBar
from toad.widgets.history_anchor import HistoryWindow
from toad.client.history_changes import PinsMessageHeader
from toad.client.reader_position import FragmentPosition
from toad.widgets.input_delivery import InputDeliveryBar, InputDeliveryDetails
from toad.widgets.message_divider import AgentActivityDivider, HeadedBody, StickyHeader
from toad.client.history_reads import NothingToRead, PaintedRead
from toad.widgets.native_history import NativeHistory
from toad.widgets.observed_thread_activity import ObservedThreadActivity
from toad.widgets.prompt import Prompt
from toad.widgets.session_details import OperationalSessionDetails, SessionDetails
from toad.widgets.splash_text import ThreadLoading
from toad.widgets.terminal import Terminal
from toad.shell import Shell
from toad.shell_slot import NoShell, ShellSlot
from toad.widgets.terminal_tool import TerminalTool
from toad.widgets.transcript_history import JumpToLatest, TranscriptHistory
from toad.widgets.agent_response import AgentResponse



from toad.session_titles import FirstPromptTitle


from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId

from toad.answer import Ask
from toad.commit_claims import (
    CAPTURED_CLAIM,
    CommitClaim,
    SnapshotPresentation,
    StartedInputClaim,
    UserInputPresentation,
)

class ShellTerminal(RightPadding, SpacedTerminalBlock, Terminal):
    """Subclass of Terminal used in the Shell view."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.overflow_x = self.styles.overflow_y = "scroll"

    @dataclass
    class Terminate(Terminal.TerminalMessage):
        terminal: ShellTerminal

    @dataclass
    class Interrupt(Terminal.TerminalMessage):
        terminal: ShellTerminal

    @dataclass
    class Resized(Terminal.TerminalMessage):
        """The shell's pty follows this terminal's size."""

        terminal: ShellTerminal
        width: int
        height: int

    def resize_process(self, width: int, height: int) -> None:
        self.post_message(self.Resized(self, width, height))

    def get_block_menu(self) -> Iterable[MenuCommand]:
        if not self.is_finalized:
            yield InterruptCommand()
            yield FocusBlockCommand(self)

    def get_clipboard_text(self) -> str:
        return "\n".join(line.content.plain for line in self.state.buffer.lines)

    @on(Mount)
    def on_mount(self) -> None:
        self.border_title = Content(self.name)


class CliDraftRender(WorkerGroup):
    """Draws the current draft; clearing the draft cancels it."""


class DraftRender(MroProjection[None]):
    """A shown draft is drawn; with no draft there is nothing to draw."""

    @handles(DraftFold)
    def shown(self, draft: DraftFold, widget: CliDraft) -> None:
        CliDraftRender.run_on(widget, widget._draw)

    @handles(NoDraft)
    def absent(self, draft: NoDraft, widget: CliDraft) -> None:
        """Nothing to draw."""


DRAFT_RENDER = DraftRender()


class CliDraft(AutoReferenceRendering, ConversationBlock, LinkedRows):
    """Core's current CLI answer, drawn with the committed transcript renderer."""


    def __init__(self):
        super().__init__()
        self.draft: DraftFold | NoDraft = NoDraft()
        self._lines: BlockLines = NoStyledLines()
        self._plan = FragmentPlan()
        self._rows: RowAcquisition = NoRows()
        self._width = 0
        self.display = False

    def invalidate_lines(self) -> None:
        self._lines = NoStyledLines(self._width)
        self._request_render()
        self.refresh(layout=True)

    def clear(self) -> None:
        # A render in flight drew the previous draft; it stops before it can show it.
        CliDraftRender.cancel_all(self)
        self.draft = NoDraft()
        self._plan = FragmentPlan()
        self._rows = NoRows()
        self._lines = NoStyledLines(self._width)
        self.display = False

    def show(self, draft: DraftFold, identity: TranscriptReadIdentity) -> None:
        if draft == self.draft:
            return
        self._plan = FragmentPlan.for_draft(draft, identity, TEXTUAL_FRAGMENT_CLASSES)
        self.draft = draft
        self._request_render()

    def _request_render(self) -> None:
        if self.is_attached and not CliDraftRender.running_on(self):
            DRAFT_RENDER.project_value(self.draft, self)

    async def _draw(self) -> None:
        while self.is_attached:
            draft = self.draft
            width = self._width or self.query_ancestor(HistoryWindow).content_size.width
            if width <= 0:
                return
            theme = self.app.colours.line_theme
            blocks = await self.app.render_processes.submit(DraftBlocksRenderTask(self._plan))
            source = LinePreparation(blocks, theme)
            # A growing draft changes at its end: what it already drew keeps its rows.
            ((request, prepared),) = await TranscriptLinesBatchRenderTask.render_for(
                self, (source,), previous=(self._rows,))
            if not request.context.current_for(self):
                continue
            if not self.is_attached:
                return
            if ((draft.turn_id, draft.item_id) != (self.draft.turn_id, self.draft.item_id)
                    or theme is not self.app.colours.line_theme):
                continue
            window = self.query_ancestor(HistoryWindow)
            window.keep_reader()
            rows = self._lines.height
            was_displayed = self.display
            self._lines = prepared.wrap(self._width or width, self.app.colours.line_renderer)
            self._rows = AcquiredRows(source, self._lines, request.context)
            self.display = True
            if not was_displayed:
                window.arrive((self,), glide_keys=())
            # A chunk that ends on the row the draft already had changes paint, not geometry:
            # asking for layout on every chunk re-arranged the window once per streamed token.
            self.refresh(layout=self._lines.height != rows)
            if window.follows_tail:
                self.call_after_refresh(window.anchor)
            if draft == self.draft:
                return

    @height_dependency(INDEPENDENT_HEIGHT)
    def get_content_height(self, container, viewport, width: int) -> int:
        if width != self._width:
            self._width = width
            self._lines = self._lines.rewrap(width)
            self._lines.schedule_styling(self)
        return self._lines.height

    def render_line(self, y: int, paint: PaintState) -> Strip:
        lines = self._lines
        if y >= lines.height:
            return self.blank_row(self._width, paint)
        return self.on_background(lines.strips_at(self.link_place)[y], paint, y)

    @property
    def line_sets(self) -> tuple[BlockLines, ...]:
        return (self._lines,)


class DraftPresentation(MroProjection[None]):
    """The CLI draft row draws a native draft and clears when Core reports none."""

    @handles(DraftFold)
    def draft(self, draft: DraftFold, widget: CliDraft, identity: TranscriptReadIdentity) -> None:
        parent = widget.parent
        if parent is not None and parent.children and parent.children[-1] is not widget:
            parent.move_child(widget, after=-1)
        widget.show(draft, identity)

    @handles(NoDraft)
    def none(self, draft: NoDraft, widget: CliDraft, identity: TranscriptReadIdentity) -> None:
        widget.clear()


DRAFT_PRESENTATION = DraftPresentation()


class SessionClock:
    """A session that never started reports no end; a started one reports its duration."""

    def report_end(
        self, launch: AgentBinding, publish: Callable[..., object], **fields: object
    ) -> None:
        """Nothing ran, so nothing ended."""


@dataclass(frozen=True)
class NotStarted(SessionClock):
    """The agent has not answered ready in this conversation."""


@dataclass(frozen=True)
class StartedAt(SessionClock):
    started: float

    def report_end(
        self, launch: AgentBinding, publish: Callable[..., object], **fields: object
    ) -> None:
        launch.publish_usage(
            publish, "agent-session-end", duration=monotonic() - self.started, **fields
        )


class MarkdownNote(RightPadding, ConversationBlock, LineMarkdown):
    """A note in the conversation, drawn as prepared lines like any response."""


class StopReasonNote(SidePadding, MarkdownNote):
    """Why a turn stopped early, framed in the error colour."""

    native_theme = (
        NativeDeclaration.of(Styles.border, Keyword("wide"), Variable(ErrorColour.name)),
    )


class UserInput(UserInputPresentation, CategorizedBlockGroup):
    @property
    def message_category(self) -> type[MessageCategory]:
        return UserCategory

    def __init__(self, content: str, *, claim: CommitClaim = CAPTURED_CLAIM,
                 headers: tuple[RouteHeader, ...] = (), clock: MessageClock = LiveMessageClock()) -> None:
        super().__init__()
        self.content = content
        self.headers = headers
        self.clock = clock
        self.claim = claim

    def compose(self) -> ComposeResult:
        # The same Gap, Divider and Body blocks committed history draws for this message.
        yield HeadedBody(self.content, headers=tuple(header.header for header in self.headers),
                         clock=self.clock, bar=UserRole, body=MessageBody)

    def get_clipboard_text(self) -> str:
        return self.content


class Note(RightPadding, SeparatedBlock, Static):

    def get_clipboard_text(self) -> str:
        return str(self.render())


class ErrorNote(ChronologicalEntry, Note):
    """A note reporting an error, framed in the error colour."""

    native_theme = (
        NativeDeclaration.of(Styles.border, Keyword("heavy"), Variable(ErrorColour.name)),
    )


class AgentThought(
    FillWidth,
    SettingVisibility,
    CategorizedConversationBlock,
    SnapshotPresentation,
    LineMarkdown,
    can_focus=True,
    setting='agent.thoughts',
):
    """A live thought drawn from the same semantic rows as saved thinking."""


    @property
    def message_category(self) -> type[MessageCategory]:
        return ThinkingCategory

    def __init__(self, thought: str):
        super().__init__(thought)

    def line_blocks(self, text: str) -> tuple[LineBlock, ...]:
        return thinking_line_blocks(text)

    @on(Click)
    def on_click(self) -> None:
        self.focus()

    async def append_fragment(self, fragment: str) -> None:
        self.append(fragment)

    async def finish_stream(self) -> None:
        pass

    def get_block_menu(self) -> Iterable[MenuCommand]:
        yield CopyThinkingCommand()


class QueuePanel(SurfacePanel):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = "85%"
        self.styles.max_width = 110
        self.styles.height = "75%"
        self.styles.padding = (1, 2)


class QueueError(AutoHeight, Static):
    native_theme = (NativeDeclaration.of(Styles.color, Variable(ErrorColour.name)),)


class QueueActions(AutoHorizontalGroup):
    """Its look is its bases."""


class QueueSendNow(ActingButton):
    """Delivers the queued inputs now."""

    async def act(self) -> None:
        await self.query_ancestor(QueueInspection).send_now()


class QueueClear(ActingButton):
    """Discards the queued inputs."""

    async def act(self) -> None:
        await self.query_ancestor(QueueInspection).clear_queue()


class QueueInspection(QueueInspectionOwner, SourceModal):
    """Shows the selected conversation's queue and delivery status; `QueueInspectionOwner`
    owns the reading and the actions, shared with Qt's `QtQueueInspection`."""

    def __init__(self, submissions: ConversationSubmissions) -> None:
        super().__init__()
        self.inspect_submissions(submissions)

    @property
    def source_view(self):
        return self.submissions.view

    def compose(self) -> ComposeResult:
        with QueuePanel():
            yield Static(self.heading)
            with VerticalScroll():
                details = ToolContent()
                details.update((self.details_block(),))
                yield details
            yield Static(self.unavailable_note)
            yield QueueError("")
            with QueueActions():
                available = self.actions_available
                yield QueueSendNow("Send now", disabled=not available)
                yield QueueClear("Clear queued inputs", disabled=not available)
                yield DismissButton("Close")

    def show_queue_error(self, text: str) -> None:
        self.query_one(QueueError).update(text)

    def close_inspection(self) -> None:
        self.dismiss()


class ThrobberVisual(Visual):
    """The activity sweep: a band of theme colours moving across one row.

    `ui_theme.effects.ACTIVITY_SWEEP` says which colours and how fast; the
    app's colours backend paints the frame the animation shows now.
    """

    def __init__(self, throbber: AboveThrobber) -> None:
        self.throbber = throbber

    def render_strips(
        self, width: int, height: int | None, style: Style, options: RenderOptions
    ) -> list[Strip]:
        throbber = self.throbber
        base = Strip([Segment("█" * width, style.rich_style)], cell_length=width)
        frame = throbber.effect_frame(throbber.effect)
        return [throbber.app.colours.paint_gradient(frame, base, edge=throbber.ink_edge)]

    def get_optimal_width(self, rules: TextFormat, container_width: int) -> int:
        return container_width

    def get_height(self, rules: TextFormat, width: int) -> int:
        return 1


class AboveThrobber(ReadsBusy, SweepEffect, FullWidth, OneRow, AnimatedContent[Ribbon]):
    """The bar above the status, in whole blocks."""

    _paint_only_render = True
    busy = reactive(False, layout=False)
    ink_edge: ClassVar[type[BlockInk]] = FullInk

    @cached_property
    def _busy_visual(self) -> ThrobberVisual:
        return ThrobberVisual(self)

    @on(Mount)
    def on_mount(self) -> None:
        self.watch_busy(self.busy)

    def watch_busy(self, busy: bool) -> None:
        if busy and self.is_mounted:
            if self.effect not in self.effects:
                self.run_effect(self.effect)
        else:
            self.stop_effect(self.effect)
        self.refresh()

    def render(self) -> ThrobberVisual | str:
        return self._busy_visual if self.busy else ""

    def compute_busy(self) -> bool:
        return self.read_busy()

    def sync(self) -> None:
        """Read the activity owner again, and let the reactive do the rest."""
        # The read *is* the recompute; it is bound to a name only because a bare
        # attribute read looks like a mistake and lints as one.
        _recomputed = self.busy


HELP_URL = "https://github.com/batrachianai/toad/discussions"

INTERNAL_EROR = f"""\
## Internal error

The agent reported an internal error:

```
$ERROR
```

This is likely an issue with the agent, and not Toad.

- Try the prompt again
- Report the issue to the Agent developer

Ask on {HELP_URL} if you need assistance.

"""


class CursorContainer(AnimatedStatic[Mix]):
    """Paint navigation over content geometry without authoring document extent.

    One column: a faint rail, and the blinking accent bar beside the rows the cursor rests on.
    """

    RAIL: ClassVar[Mix] = Mix(BackgroundColour, ForegroundColour, 0.07)

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.styles.width = 1

    @on(events.Mount)
    def on_mount(self) -> None:
        self.watch(
            self.query_ancestor(Window), "has_focus", self.app.colours.clock.refresh
        )
        self.run_effect(CURSOR_BLINK)

    @property
    def animation_visible(self) -> bool:
        return super().animation_visible and self.query_ancestor(Window).has_focus

    def _effect_region(self) -> Region | None:
        cursor = self.query_ancestor(Conversation).navigation.cursor
        visible = cursor.visible_region
        if not isinstance(visible, Region):
            return None
        if visible.height == 0:
            return Region(0, 0, 1, 0)
        return Region(0, visible.y - self.region.y, 1, visible.height)

    def render_lines(self, crop: Region) -> list[Strip]:
        colours = self.app.colours
        strips = [colours.paint_mix(self.RAIL, Strip([Segment("▌")], cell_length=1))] * crop.height
        if crop.y == 0 and strips:
            strips[0] = Strip([Segment(" ")], cell_length=1)
        # Selection belongs to ContentNavigation. The published scene supplies
        # its current position, including nested and lazily replaced bodies.
        # This column's own placement is the fact the compositor's arranged map would only
        # restate, and asking that map for it by key raised KeyError: CursorContainer() in a
        # frame that cropped none of this column (Toad log KeyError_2026-11-07T15_52_49).
        cursor = self.query_ancestor(Conversation).navigation.cursor
        selected = colours.paint_mix(self.effect_frame(CURSOR_BLINK), Strip([Segment("▌")], cell_length=1))
        for row in cursor.visible_region.rows_within(self.region.y + crop.y, crop.height):
            strips[row] = selected
        return strips


class FocusPromptAction(WindowAction):
    """Go to the latest content and focus its prompt."""

    keys = {TextEntryMode: ("end",)}
    show = True

    def apply(self, window: Window) -> None:
        window.query_ancestor(Conversation).focus_prompt()


class Window(
    ShowsLatestJumpBar,
    RightPadding,
    StableGutter,
    CoreEventReceiver,
    HistoryWindow,
    PinsMessageHeader,
    actions=(WindowAction,),
):
    HELP = """\
## Conversation

This is a view of your conversation with the agent.

- **cursor keys** Scroll
- **alt+up / alt+down** Navigate content
- **start typing** Focus the prompt
"""
    BINDING_GROUP_TITLE = "View"

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.jump_bar = JumpBar(BackToBottom(JumpBar.label))
        self.sticky_header = StickyHeader(self)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.align = ("left", "bottom")

    def compose(self) -> ComposeResult:
        yield self.sticky_header
        yield self.jump_bar

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        self.repin_header()

    def message_top(self, key: FragmentKey) -> float | None:
        location = FragmentPosition(key, 0.0, 1, block=0).page(self)
        return location.destination(self, 0.0) if location.laid_out(self) else None

    def prepare_viewport(self) -> None:
        """Committed geometry can change the top row's message at an unchanged offset
        (a reflow, a filter, replaced pages, a restored tab); pin from that scene too."""
        super().prepare_viewport()
        self.repin_header()

    @on(events.Mount)
    def on_mount(self) -> None:
        super().on_mount()
        self.tail_follow_changed()

    def _arrange_scrollbars(self, region: Region):
        """Place the vertical bar after the viewport's trailing separator."""
        for scrollbar, scrollbar_region in super()._arrange_scrollbars(region):
            if scrollbar is self.vertical_scrollbar:
                scrollbar_region = scrollbar_region.translate(
                    (self.styles.padding.right, 0)
                )
            yield scrollbar, scrollbar_region

    def _after_jump_bar_change(self, shown: bool) -> None:
        if self.is_attached:
            self.query_ancestor(Conversation).refresh_bindings()

    @on(events.Key)
    def hand_typing_to_the_prompt(self, event: events.Key) -> None:
        """Typing in the window is typing in the prompt. A key the window received after the
        burst moved focus belongs to the prompt's typing target, so a burst arrives whole and
        in order."""
        conversation = self.query_ancestor(Conversation)
        if self.has_focus:
            if not conversation.starts_typing(event):
                return
            conversation.start_typing()
        elif self.has_focus_within:
            return
        event.stop()
        event.prevent_default()
        target = conversation.prompt.typing_target
        if target is not None:
            target.post_message(events.Key(event.key, event.character))

    @on(JumpToLatest.Requested)
    def on_back_to_bottom(self, event: JumpToLatest.Requested) -> None:
        event.stop()
        self.query_ancestor(Conversation).jump_to_latest()


class AgentWindow(Window):
    """The window of an agent conversation: a drawn frame lets its transcript publish again."""

    def prepare_viewport(self) -> None:
        super().prepare_viewport()
        self.query_ancestor(Conversation).transcript.retry()


from toad.client.agent_schema import Command
from toad.agent_turn_events import AgentTurnEvents
from toad.catalog_actions import CatalogCommandAction
from toad.screens.action_modal import ActionModal
from toad.widget_actions import DeclaredWidgetActions, NativeMethodKeys
from toad.widgets.plan import ConversationPlan
from toad.acp.session_agent import SessionAgent
from collections.abc import Awaitable, Sequence
from toad.client.composer_pool import ComposerDraft
from toad.delivery_failure_view import ComposerPark
from toad.client.bus_submission import ConversationSubmission
from rich.text import Text as RichText
from toad.client.bus_submission import SubmissionView
from textual.worker import Worker


class MenuBinding(ModeBinding):
    """A block-menu command's key, in the mode the menu is open in."""

    action: MenuCommand

    @property
    def invocation(self) -> KeyInvocation:
        return type(self.action)

    @classmethod
    def of(cls, command: MenuCommand, mode: type[TextEntryMode]) -> tuple[ModeBinding, ...]:
        return tuple(
            binding
            for key in type(command).default_keys()
            for binding in cls(
                key=key,
                action=command,
                mode=TextEntryMode,
                description=command.description,
                show=False,
            ).for_mode(mode)
        )


class MenuKey(RightPadding, Bold, NonSelectableLabel):
    """Its look is its bases."""


class MenuDescription(FillWidth, NonSelectableLabel):
    """Its look is its bases."""


class MenuOption(FillAutoHeight, SidePadding, ListItem, ToadNode):
    ALLOW_SELECT = False
    DEFAULT_LAYOUT = HorizontalLayout

    def __init__(self, command: MenuCommand) -> None:
        self.command = command
        super().__init__()

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.overflow_x = self.styles.overflow_y = "auto"
        self.styles.expand = "optimal"

    def compose(self) -> ComposeResult:
        yield MenuKey(" ")
        yield MenuDescription(self.command.description)

    def refresh_key(self) -> None:
        keys = BlockMenu.command_keys(self.command, self.app.settings)
        self.query_one(MenuKey).update(Menu.input_modality.menu_keys(keys) or " ")


    @on(events.Enter)
    @on(events.Leave)
    def on_enter_or_leave(self, event: events.Enter | events.Leave) -> None:
        event.prevent_default()
        event.stop()

    @on(events.MouseMove)
    def on_mouse_move(self, event: events.MouseMove) -> None:
        self._select_pointer()

    def _select_pointer(self) -> None:
        if isinstance(self.parent, ListView):
            self.parent.index = self.parent.children.index(self)


class Menu(
    BlockMenu,
    DismissibleOverlay,
    UntintedTonePaint,
    TransparentBackground,
    AutoHeight,
    ListView,
    MenuOwner,
    can_focus=True,
):

    native_theme = (NativeDeclaration.of(Styles.color, Variable(ForegroundColour.name)), NativeDeclaration.of(Styles.border, Keyword("round"), Variable(AccentColour.name)))

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.margin = (1, 1)
        self.styles.max_width = "100%"
        self.styles.position = "absolute"
        self.styles.constrain_x = self.styles.constrain_y = "inside"

    @dataclass
    class OptionSelected(Message):
        """The user selected on of the options."""

        menu: Menu
        command: MenuCommand

    def __init__(self, conversation: MenuConversation, owner: Widget,
                 commands: Sequence[MenuCommand], *args, focus_owner: Widget, **kwargs) -> None:
        self.conversation = conversation
        self.block = owner
        self._focus_owner = focus_owner
        self._commands = self.ordered(commands)
        super().__init__(*args, **kwargs)

    @classmethod
    def keymap_claims(cls, mode: type[TextEntryMode]) -> tuple[KeymapClaim, ...]:
        return (
            *super().keymap_claims(mode),
            *(KeymapClaim(declaration, declaration.default_keys())
              for declaration in MenuCommand.members_with(MenuCommand)),
        )

    def binding_map(self, mode: type[TextEntryMode]) -> BindingsMap:
        return BindingsMap.merge((super().binding_map(mode), BindingsMap(
            binding for command in self._commands for binding in MenuBinding.of(command, mode))))

    def _insert_options(self) -> None:
        self.extend(
            MenuOption(command) for command in self._commands
        )

    @on(Mount)
    def on_mount(self) -> None:
        self._insert_options()
        self.screen.bindings_updated_signal.subscribe(self, self.refresh_keys)
        self.call_after_refresh(self.refresh_keys)

    def refresh_keys(self, _screen: object = None) -> None:
        for option in self.query(MenuOption):
            option.refresh_key()

    async def activate_index(self, index: int) -> None:
        self.activate_command(self._commands[index])

    def activate_command(self, command: MenuCommand) -> None:
        self.post_message(self.OptionSelected(self, command))
        self.dismiss_control()

    def dismiss_control(self) -> None:
        if self.is_leaving:
            return
        if self.has_focus:
            self.screen.set_focus(self._focus_owner, scroll_visible=False)
        self.display = False
        self.remove()

    @on(Blur)
    def on_blur(self) -> None:
        self.dismiss_control()

    @on(ListView.Selected)
    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        event.stop()
        await self.activate_index(event.index)


class GoalEditPanel(AutoHeight, ModalPanel):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = "85%"
        self.styles.max_height = "90%"
        self.styles.padding = 1


class GoalEditor(AutoSpaced, MentionPrompt):
    """Mention-enabled goal editor without a conversation or delivery authority."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.dock = "none"
        self.styles.max_height = 20

    @property
    def holds_input(self) -> bool:
        return False


class GoalEditProgress(ThreeRowMaxHeight, AutoSpacedBelow, MutedStatic):
    pass


class GoalEditError(Static):
    """Why the backend refused the edit."""


class GoalEditButtons(AutoHorizontalGroup):
    """Its look is its bases."""


class GoalEditButton(RightMargin, Button):
    """Its look is its bases."""


class GoalSave(ConfirmButton, GoalEditButton):
    """Saves the edited objective."""


class GoalCancel(DismissButton, GoalEditButton):
    """Leaves the objective as it was."""


class GoalEdit(
    TakesInputContract,
    GoalEditorMentions,
    Confirms,
    CoreEventDismissibleScreen[None],
):
    AUTO_FOCUS = "ChannelTextArea"

    def __init__(
        self,
        goal: Goal,
        *,
        project: Checkout,
        on_save: Callable[[str], Awaitable[None]],
    ):
        super().__init__()
        self.goal = goal
        self.on_save = on_save
        self.saving = False
        self.editor = GoalEditor(project=project)

    def compose(self) -> ComposeResult:
        with GoalEditPanel():
            yield Static(
                "Edit objective · @ mentions · Tab completes · Enter saves",
                markup=False,
            )
            yield self.editor
            if self.goal.progress:
                yield GoalEditProgress(
                    f"Progress (read-only): {self.goal.progress}",
                    markup=False,
                )
            yield GoalEditError("", markup=False)
            with GoalEditButtons():
                yield GoalSave("Save", variant="primary")
                yield GoalCancel("Cancel")

    @on(Mount)
    def on_mount(self) -> None:
        self.editor.text = self.goal.text
        self.open_mentions()

    def run_mention_read(self, read: Callable[[], Awaitable[None]]) -> None:
        """The screen's worker, which ends with the screen."""
        self.run_worker(read(), group=GoalMentionRead.group, exclusive=GoalMentionRead.exclusive)

    def take_input(self, event: UserInputSubmitted) -> None:
        self.run_worker(partial(self.save, event.body), group="submit", exclusive=False)

    async def save(self, text: str) -> None:
        if not text.strip() or self.saving:
            return
        self.saving = True
        save_button = self.query_one(GoalSave)
        save_button.disabled = True
        try:
            await self.on_save(text.strip())
        except Refused as error:
            self.query_one(GoalEditError).update(str(error))
        else:
            self.dismiss()
        finally:
            self.saving = False
            save_button.disabled = False

    async def confirm(self) -> None:
        await self.save(self.editor.text)

    def dismiss_control(self) -> None:
        if not self.saving:
            super().dismiss_control()


class ShellPrompt(RightMargin, PrimaryText, NonSelectableLabel):
    """The `$` before a shell command."""


class ShellResult(ConversationBlock, CommitBarrier, containers.HorizontalGroup):
    native_theme = (
        NativeDeclaration.of(Styles.border_left, Keyword("blank"), Variable(PrimaryColour.name)),
        NativeDeclaration.of(Styles.background, Variable(ForegroundColour.name), Percent(4)),
    )

    def __init__(
        self,
        source: ShellCommandOutput,
        *,
        disabled: bool = False,
    ) -> None:
        self.source = source
        super().__init__(disabled=disabled)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.padding = (1, 0)
        self.styles.margin = (1, 1, 1, 0)

    def compose(self) -> ComposeResult:
        yield ShellPrompt("$", markup=False)
        yield Static(highlight(self.source.command, language="sh"))

    def get_clipboard_text(self) -> str:
        return self.source.command


class ACPToolCallContent(containers.VerticalGroup):

    def __init__(
        self,
        content: tuple[ToolOutputPart, ...],
    ) -> None:
        self.parts = content
        super().__init__()

    def compose(self) -> ComposeResult:

        content = ToolContent()
        content.update(tuple(block for part in self.parts for block in part.line_blocks))
        yield content


class AttachedSurfaceBinding(ViewSurfaceBinding):
    def __init__(self, target, events: CoreEventStream):
        self.lend(target, target.subscribe_core(events))

    def prepare(self, controller: AgentController) -> None:
        app = self.target.app
        controller.task_runner = ProcessTaskRunner(app.render_processes)

    async def _post_native(
        self,
        message: Publication,
        target,
        widget: Widget,
        retirement: AsyncExitStack,
    ):
        if not self.owns_publication(message, target):
            return False
        retirement.push_async_callback(target.transcript.retire_presentations, target.contents, target.output, [widget])
        await target.post(widget, new_block=True)
        return self.owns_publication(message, target) and widget.is_attached

    async def show_tool_call(self, message, target, status):
        event = message.event
        request = message.publisher.tools.presentation(event).request
        parts = await target.app.preparation.run_thread(
            ToolOutput.capture_projection,
            status,
            event.scope,
        )
        if not self.owns_publication(message, target):
            return
        async with AsyncExitStack() as retirement:
            for part in parts:
                for sent in part.standalone_messages:
                    body = OutgoingMessage(sent.message, row=sent.row, binding=self, request=request)
                    if not await self._post_native(message, target, body, retirement):
                        return
            if not self.owns_publication(message, target):
                return
            shown = [tool for tool in target.contents.query(ToolCall)
                     if tool.tool_call.call.tool_call_id == event.tool_call.call.tool_call_id]
            stale = [tool for tool in shown if tool.binding is not self or tool.request is not request]
            if stale:
                await target.transcript.retire_presentations(target.contents, target.output, stale)
            if not self.owns_publication(message, target):
                return
            current = [tool for tool in shown if tool not in stale]
            for tool in current:
                tool.update_tool_call(status, output_parts=parts)
            if not current:
                tool = ToolCall(status, output_parts=parts, binding=self, request=request,
                                source_claim=message.publisher.tools.presentation(event).source_claim)
                if not await self._post_native(message, target, tool, retirement):
                    return
            if self.owns_publication(message, target):
                retirement.pop_all()

    def prepare_terminal(self, state: TerminalState) -> None:
        target = self.target
        if target is not None:
            state.update_size(*target.get_terminal_dimensions())

    def prepare_shell(self, source) -> None:
        if (target := self.target) is not None:
            target.working_directory = source.working_directory
            source.update_size(*target.get_terminal_dimensions())

    async def present_shell(self, output: ShellOutput) -> None:
        if (target := self.target) is not None:
            await self.dispatch(output, target)

    @handles(ShellCommandOutput)
    async def show_shell_command(self, output: ShellCommandOutput, target):
        if not any(result.source is output for result in target.contents.query(ShellResult)):
            await target.post(ShellResult(output))

    @handles(ShellTerminalOutput)
    async def show_shell_terminal(self, output: ShellTerminalOutput, target):
        if not output.attached:
            terminal = next(
                (terminal for terminal in target.query(ShellTerminal) if terminal.state is output.state), None
            )
            if terminal is None:
                terminal = await target.new_terminal()
            output.attach(terminal)

    def shell_failed(self, error: Exception) -> None:
        if (target := self.target) is not None:
            target.app.show_error(error, "Unable to start shell; check your settings")

    def permission_changed(self, view) -> None:
        view.refresh_bindings()

    @handles(DiffPermissionPresentation)
    async def show_file_permission(
        self,
        presentation: DiffPermissionPresentation,
        view,
        request: PermissionRequest,
    ):
        screen = PermissionReview(request, view, presentation.diffs, self)
        app = view.app
        if not request.watch(self, screen.retire):
            return
        try:
            app.input_attention.require(screen)
            app.input_attention.notify(
                f"{view.agent_title} would like to write files", title="Permissions request", sound="question"
            )
            result = await app.push_screen_wait(screen, mode=view.screen.id)
            request.answer(self, result)
        finally:
            app.input_attention.release(screen)

    @handles(InlinePermissionPresentation)
    async def show_inline_permission(
        self,
        presentation: InlinePermissionPresentation,
        view,
        request: PermissionRequest,
    ):
        parts = tuple(
            preview for item in presentation.parts if (preview := decode_content(item).permission_preview()) is not None
        )

        def answer(answer: Answer):
            request.answer(self, answer)

        ask = view.ask(
            request.options, presentation.title, partial(ACPToolCallContent, parts) if parts else None, answer
        )

        def retire():
            if view.is_attached:
                view.prompt.remove_ask(ask)

        request.watch(self, retire)

    @handles(DialogPermissionPresentation)
    async def show_dialog_permission(
        self,
        presentation: DialogPermissionPresentation,
        view,
        request: PermissionRequest,
    ):
        view.open_dialog(presentation.spec, partial(request.resolve, self))

        def retire():
            if view.is_attached:
                view.prompt.remove_dialog(presentation.spec)
                view.refresh_bindings()

        request.watch(self, retire)

    def schedule_terminal_presentation(self, controller: AgentController):
        if (target := self.target) is not None:
            target.call_later(controller.start_terminal_presentation, target)

    def post(self, message: Message):
        target = self.target
        # MessagePump decides whether to accept messages while closing/closed.
        return target.post_message(message) if target is not None else False

    def publish_terminal(self, controller: TerminalController, terminal_id: str, execution: TerminalExecution):
        return self.post(TerminalTool.Projection(self, controller, terminal_id, execution))

    def owns_terminal(self, projection: TerminalTool.Projection, target):
        """Same original surface, controller lifetime and acquired address."""
        if not self.owns(target):
            return False
        return projection.controller.owner.owns_terminal(
            self, projection.controller, projection.terminal_id, projection.execution,
        )

    async def present_terminal(self, projection: TerminalTool.Projection, target):
        if not self.owns_terminal(projection, target):
            return
        shown = [tool for tool in target.query(TerminalTool) if tool.terminal_id == projection.terminal_id]
        for existing in shown:
            if existing.execution is projection.execution:
                self.attach_terminal_reader(projection.execution, existing)
                return  # Reuse the original bounded rendering resource.
            await existing.remove()  # A replaced ACP controller may reuse its address.
        if not self.owns_terminal(projection, target):
            return
        terminal = TerminalTool(projection.execution, terminal_id=projection.terminal_id)
        await target.post(terminal)
        if not self.owns_terminal(projection, target):
            await terminal.remove()
            return
        self.track_surface_reader(projection.execution, terminal)


@dataclass(frozen=True)
class StartedPublicationWork(WorkerGroup, PublicationWork):
    """A publication worker of one kind, started and joined through that kind."""

    worker: Worker[None]
    @classmethod
    def start(cls, view: DOMNode, task: Callable[[], object]) -> Self:
        return cls(cls.run_on(view, task))

    @classmethod
    def cancelled_work(cls, view: DOMNode) -> tuple[Self, ...]:
        return tuple(map(cls, cls.cancel_all(view)))

    @property
    def is_finished(self) -> bool:
        return self.worker.is_finished

    def runs(self, worker: Worker) -> bool:
        return worker is self.worker

    def cancel(self) -> None:
        self.worker.cancel()

    async def joined(self) -> None:
        self.worker.cancel()
        try:
            await self.worker.wait()
        except WorkerCancelled:
            pass

    async def settled(self) -> None:
        await self.worker.wait()


class WindowPublicationWork(StartedPublicationWork):
    """Publishes the window's commits; a newer request supersedes a running one."""

    exclusive = True


class SourcePublicationWork(StartedPublicationWork):
    """Reads the queued source publications in order."""


class GoalSession(GoalControlsSession[GoalSource]):
    """The Textual goal controls: the optional modal for this view's goal source. It is the
    GoalControlsSession the GoalInteraction family acts on; the base owns the writes and the
    `change`/`open_history` envelopes, so only the Textual presentation lives here."""

    def __init__(self, view: GoalView[GoalSession]):
        self.view = view
        self._modal: ReferenceType[ModalScreen[None]] | None = None

    @property
    def modal(self) -> ModalScreen[None] | None:
        return self._modal() if self._modal is not None else None

    @property
    def display(self):
        return self.view.goal_display

    @property
    def execution(self) -> GoalExecutionControls:
        return self.view.goal_execution

    def owns(self, source: GoalSource) -> bool:
        view = self.view
        if not view.is_attached:
            return False
        return view.goal_controls is self and view.goal_source is source

    def present(self, modal: ModalScreen[None]) -> None:
        self._modal = ref(modal)
        self.view.app.push_screen(modal)

    @property
    def host(self):
        return self.view.app

    @property
    def binding(self) -> GoalSource:
        return self.view.goal_source

    async def refresh(self, binding: GoalSource) -> None:
        await self.view.goal_observation.refresh()

    def report_unavailable(self, heading: str) -> None:
        self.view.feedback.flash(heading)

    def after_change(self, binding: GoalSource) -> None:
        self.view.prompt.focus()

    def history_view(self, page: GoalHistoryPage) -> GoalDetails:
        return GoalDetails(self.view, history=page.history)

    async def edit_view(self, goal: Goal, on_save: Callable[[str], Awaitable[None]]) -> GoalEdit:
        """Build the goal's editor; it reads its own mention candidates from the sidebar."""
        return GoalEdit(goal, project=self.view.project_path, on_save=on_save)

    def toggle_collapsed(self) -> None:
        bar = self.view.goal_bar
        bar.collapsed = not bar.collapsed

    def close(self) -> None:
        modal = self.modal
        if modal is not None and modal.is_attached:
            modal.dismiss()
        self._modal = None


class SourcesScope(DOMNode):
    """The ancestor that presents a conversation: its sources, and the editing mode its prompt
    starts in."""

    @property
    @abstractmethod
    def operational_sources(self) -> SessionSources: ...

    @property
    @abstractmethod
    def initial_editing_mode(self) -> EditingMode: ...


class Conversation(
    AgentSessionControl,
    TextualProviderLoginPresentation,
    AgentTurnEvents,
    FirstPromptTitle,
    ColumnLayout,
    GoalView[GoalSession],
    TranscriptView,
    FollowsLayoutPreferences,
    QueueEvidenceOwner,
    ConversationCommsHandlers,
    NativeMethodKeys,
    AgentBoundConversation,
    WorkspaceHosted,
    SubmissionView,
    AgentConversation,
    CategoryFilterView,
    containers.Vertical,
    MenuConversation,
    ReadsCommandCatalog,
    ThreadModelPicking,
    AddressesItsThread,
    AgentConversationCommands,
    SourcedConversation,
    BoundViewHost,
    ConversationSurface,
    actions=(ConversationAction,),
):
    """Holds the agent conversation (input, output, and various controls / information)."""

    contents = getters.query_one(ConversationContents)
    thread_presentation: ThreadPresentation = NoThreadPresentation()

    @property
    def transcript_history(self) -> TranscriptHistory:
        """The single TranscriptHistory child BoundView drives. Kept here so Textual's
        Conversation answers the shared BoundViewHost contract — Qt's views answer
        the same member with their own history."""
        history, = self.contents.query_children(TranscriptHistory)
        return history
    """The agent thread's latest settled presentation."""

    _unpublished_presentation: ThreadPresentation = NoThreadPresentation()
    """An observed presentation whose transcript refresh waits for this view to be shown."""

    @property
    def is_current_session(self) -> bool:
        """Whether this conversation's owning session is still selected."""
        return self.query_ancestor(SessionScope).is_current

    @cached_property
    def navigation(self) -> ContentNavigation:
        return ContentNavigation(self.contents)

    def accepts_menu_owner(self, owner: Widget) -> bool:
        return self.is_current_session and self.navigation.accepts_menu_owner(owner)

    def open_line_link(self, link: LineLink) -> None:
        self.transcript.binding.history.dispatch_sync(link)

    @property
    def operational_sources(self) -> SessionSources:
        return self.query_ancestor(SourcesScope).operational_sources

    @property
    def goal_source(self) -> GoalSource:
        """Where this view reads and changes its owner's goal: its sources say (an agent's, or
        Core's for a CLI's mailbox)."""
        return self.operational_sources.goal_source(self)

    @property
    def thread_identity(self) -> SessionIdentity:
        """The thread this view's session is, or that it is bound to none."""
        return self.query_ancestor(SessionScope).thread_identity

    def goal_owner(self) -> ThreadIncarnation | None:
        """The thread incarnation whose goal this view shows, once its session names one."""
        return self.thread_identity.optional_thread_incarnation()

    @property
    def coordination_root(self) -> str | None:
        """The bus root the view's session reads its thread from."""
        return self.query_ancestor(SessionScope).coordination_root

    def transcript_scope(self) -> TranscriptScope:
        """The native session identity whose canonical transcript this view shows."""
        return self.query_ancestor(SessionScope).origin.transcript_scope()

    @handles(NoThreadPresentation)
    def _no_thread_source(self, presentation: NoThreadPresentation) -> object:
        self._unpublished_presentation = presentation
        return self.DISCARD

    def apply_bound_agent(self, agent: SessionAgent) -> None:
        self._update_model_info()
        self.thread_status = agent.status_text()
        if agent.ready:
            self.session_ready()
            self.call_later(self.goal_observation.invalidate)
            self.call_later(self.delivery_observation.invalidate)

    def agent_connected(self, agent: SessionAgent) -> None:
        self.feedback.flash(Content.assemble(agent.get_info(), " connected"), style="success")
        self.launch.publish_usage(self.app.application.publish_usage, "agent-session-begin")

    def on_turn_cancelling(self) -> None:
        if self._loading is not None and self._loading.is_attached:
            self._loading.update("Cancelling…")

    def report_turn_cancel_outcome(self, cancelled: bool) -> None:
        if cancelled:
            self.feedback.flash("Turn cancelled", style="success")
        else:
            self.feedback.flash("Agent declined to cancel. Please wait.", style="error")

    project_path = var[Checkout](Required())

    working_directory: var[str] = var("")

    agent_binding: var[AgentConnection] = var(NoAgentConnection, bindings=True)
    agent_info: var[Content] = var(Content())
    model_history_scope = var("")

    def show_agent_info(self, text: str) -> None:
        """The info bar's agent text, which shared owners answer as plain text."""
        self.agent_info = Content(text)

    @property
    def mode_selection_available(self) -> bool:
        return bool(self.agent_binding.available_modes)

    input_delivery: var[DeliveryView] = var(DeliveryView())

    native_history_status: var[type[CursorStatus]] = var(lambda: HiddenCursorStatus)

    goal_display: var[GoalDisplay] = var(NoGoal())

    goal_execution: var[GoalExecutionControls] = var(IdleGoalExecution())

    title = var("")

    def __init__(
        self,
        project_path: Checkout,
        launch: AgentBinding = NoAgent(),
        agent_session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId(),
        session_pk: int | None = None,
        session_title: str | None = None,
        initial_prompt: str | None = None,
        transcript: TranscriptPresentation | None = None,
    ) -> None:
        super().__init__()
        self.turns = ConversationTurn(
            self._turn_changed, lambda: self.agent_binding.presentation.turns
        )
        self.throbber_above = AboveThrobber(self.working)
        self._initialize_session(
            project_path,
            launch,
            agent_session_id,
            session_pk,
            session_title,
            initial_prompt,
            transcript,
        )

    def _initialize_session(
        self,
        project_path: Checkout,
        launch: AgentBinding = NoAgent(),
        agent_session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId(),
        session_pk: int | None = None,
        session_title: str | None = None,
        initial_prompt: str | None = None,
        transcript: TranscriptPresentation | None = None,
    ) -> None:
        self.set_reactive(Conversation.project_path, project_path)
        self.set_reactive(
            Conversation.working_directory, str(project_path)
        )
        self.output = LiveOutput(self)
        self._loading: Loading | None = None
        self._mcp_live_note: Note | None = None
        self._private_cursor_sequence = 0
        self.submissions = ConversationSubmissions(self)
        self._agent_activity_boundary = AgentActivityBoundary()
        self._last_escape_time = 0.0
        self.launch = launch
        self._thread_loading = ThreadLoading.initial_contents(launch)
        self.set_reactive(
            Conversation.model_history_scope,
            launch.selected_agent("", attrgetter("identity")),
        )
        self._agent_session_id = agent_session_id
        self._session_pk = session_pk
        self._auto_title_eligible = (
            not agent_session_id.bound and session_title is None
        )
        self._agent_fail = False
        self._mouse_down_offset: Offset | None = None

        self.project_data_path = paths.get_project_data(project_path)
        self.input_histories = InputHistories(
            self.project_data_path,
            agent_session_id.selected(
                f"session-{session_pk}" if session_pk is not None else "", str
            ),
        )

        self.session_clock: SessionClock = NotStarted()
        self._require_check_prune = False

        self._turn_count = 0

        self._initial_prompt = initial_prompt
        self._native_agent_started_here = False

        self.goal_observation = GoalObservation(self)
        self.goal_controls = GoalSession(self)
        self.delivery_observation = InputDeliveryObservation(self)
        self.transcript = (
            transcript if transcript is not None else TranscriptPresentation()
        )
        self.cli_draft = CliDraft()
        self.tool_expansions: dict[str, bool] = {}
        # Both explicit eviction and Textual unmount consume this same lifetime.
        # The stack removes callbacks before calling them and continues on error.
        self._source_resources = AsyncResourceRelease()
        self._source_resources.push_async_callback(
            SessionObservation.close_all,
            self.goal_observation,
            self.delivery_observation,
        )
        self._source_resources.callback(self.output.retire)
        self._source_resources.push_async_callback(self.transcript.detach, self)
        self._source_resources.callback(self.goal_controls.close)

    @on(events.Unmount)
    async def on_unmount(self) -> None:
        async with AsyncResourceRelease() as release:
            release.callback(self._publish_session_end)
            release.push_async_callback(self.agent_binding.retire_surface, self)
            release.push_async_callback(self._release_source_resources)

    def _publish_session_end(self) -> None:
        self.session_clock.report_end(
            self.launch,
            self.app.application.publish_usage,
            agent_session_fail=self._agent_fail,
            shell_count=self._shell_count,
            turn_count=self._turn_count,
        )

    async def _release_source_resources(self) -> None:
        """Release the view's acquired sources once, completing every step."""
        await self._source_resources.aclose()

    async def release_native_session(self) -> None:
        """Release this view's sources and agent before its tree is removed.

        The view is removed right after (its only caller removes the tree), so
        dropping the agent projects nothing: setting it through its watchers
        restyled the prompt and re-derived the title of a closing tab.
        """
        async with AsyncResourceRelease() as release:
            release.callback(self.take_initial_prompt)
            release.callback(
                self.set_reactive, Conversation.agent_binding, NoAgentConnection()
            )
            await self._release_source_resources()

    def resume_retained_history(self) -> None:
        """The selected view restores its existing non-native pager resources."""
        for history in self.contents.line_histories():
            history.state.resume_if_parked(history)

    def session_ready_guard(self):
        presentation = self.transcript
        return lambda: (
            self.transcript is presentation
            and presentation.binding.matches(self)
        )

    async def present_welcome_note(self, text: str) -> None:
        await self.post(MarkdownNote(text))

    def focus_session_model_choice(self) -> None:
        self.prompt.model_switcher.focus()

    def submit_initial_prompt(self, event: input_events.UserInputSubmitted) -> None:
        # After the composer holds its restored draft: a refused prompt joins that draft.
        self.call_later(self.take_input, event)

    @handles(core_events.ConfigurationChanged)
    async def on_acp_configuration_changed(self, event: core_events.ConfigurationChanged) -> None:
        self._update_model_info()
        for prompt in self.query(Prompt):
            prompt.sync_configuration()
            prompt.sync_session()
        if self._initial_prompt is not None and self.agent_binding.ready:
            self.session_ready()
        self.refresh_bindings()

    def _update_model_info(self) -> None:
        self.show_agent_info(self.agent_binding.model_info(self.agent_title))

    @handles(AgentReady)
    async def on_agent_ready(self, event: AgentReady) -> None:
        if not event.reconnected:
            self.session_clock = StartedAt(monotonic())
            self.agent_binding.connected(self)

        self.session_ready()
        self.prompt.sync_session()
        self.arm_thread_read()
        self.refresh_thread_status()
        self.call_later(self.goal_observation.invalidate)
        self.call_later(self.delivery_observation.invalidate)
        self.transcript.binding.request(self.transcript)

    def watch_agent_binding(self, binding: AgentConnection) -> None:
        # A presentation remount is not a fresh attachment. Start at the
        # Agent's current projection/floor so previously queued updates cannot
        # revive proof after its reducer entered quarantine or evidence loss.
        attachments = binding.presentation.attachments
        self.native_history_status = attachments.cursor
        self._private_cursor_sequence = attachments.cursor_sequence
        self.submissions.reset()
        # The observed presentation is Core's answer for this thread, not the
        # agent's; it stays until the next observation replaces it.
        self.arm_thread_read()
        if self.is_attached:
            self.refresh_thread_status()
        self.turns.bound()
        binding.update_view(self)

        if self.is_mounted:
            self.update_slash_commands()

    _shell_slot: var[ShellSlot] = var(NoShell())
    _terminal_count: int = 0
    _shell_count: int = 0

    @property
    def shell(self) -> Shell:
        """The live shell, started in the working directory when none is running."""
        self._shell_slot = held = self._shell_slot.running(self._start_shell)
        return held.shell

    def _start_shell(self) -> Shell:
        settings = self.settings
        shell = Shell(
            self.working_directory,
            terminal_size=self.get_terminal_dimensions(),
            shell=settings.shell.command,
            start=settings.shell.command_start,
        )
        shell.start(self.agent_surface(shell.events))
        return shell

    async def adopt_shell(self, slot: ShellSlot) -> None:
        """Show a shell this view did not start, such as one kept while detached."""
        self._shell_slot = slot
        await slot.attach(self.agent_surface)

    async def release_shell(self) -> ShellSlot:
        """Hand the shell back to its keeper; this view stops showing it."""
        slot, self._shell_slot = self._shell_slot, NoShell()
        await slot.detach()
        return slot

    async def change_shell_directory(self, path: str) -> None:
        await self._shell_slot.change_directory(path)

    @property
    def shell_directory_pending(self) -> bool:
        return self._shell_slot.directory_pending

    async def post_shell(self, command: str) -> None:
        if command.strip():
            self._shell_count += 1
            width, height = self.get_terminal_dimensions()
            await self.shell.send(command, width, height)

    @on(ShellTerminal.Resized)
    def on_shell_terminal_resized(self, event: ShellTerminal.Resized) -> None:
        self.shell.update_size(event.width, event.height)

    def get_terminal_dimensions(self) -> tuple[int, int]:
        """The (width, height) a new terminal starts at."""
        window = self.window
        width = max(16, window.size.width - 2 - window.styles.scrollbar_size_vertical)
        height = max(8, window.scrollable_content_region.height)
        return width, height

    def _live_terminals(self) -> list[ShellTerminal]:
        """Shown shell terminals whose command has not finished, oldest first."""
        return [
            terminal
            for terminal in self.query(ShellTerminal)
            if terminal.display and not terminal.is_finalized
        ]

    @property
    def has_live_terminal(self) -> bool:
        return bool(self._live_terminals())

    async def new_terminal(self) -> ShellTerminal:
        """Mount a hidden terminal for the shell, replacing a blank one."""
        for blank in self._live_terminals()[-1:]:
            if blank.state.buffer.is_blank:
                blank.finalize()
                await blank.remove()
        self._terminal_count += 1
        width, height = self.get_terminal_dimensions()
        terminal = ShellTerminal(
            name=f"terminal #{self._terminal_count}",
            size=(width, height),
            get_terminal_dimensions=self.get_terminal_dimensions,
        )
        terminal.display = False
        terminal = await self.post(terminal)
        self.refresh_bindings()
        return terminal

    def focus_terminal(self) -> None:
        for terminal in self._live_terminals()[-1:]:
            terminal.focus()

    async def interrupt_shell(self) -> None:
        """Menu and keyboard interruption share the live terminal's eligibility."""
        if self.has_live_terminal:
            await self.shell.interrupt()
            self.flash_success("Command interrupted")

    def park_reader(self) -> None:
        self.window.park_reader(self.contents)

    def thread_presented(self, presentation: ThreadPresentation) -> None:
        """A settled member owns whether this view has source work to publish."""
        self.thread_presentation = presentation
        self._update_model_info()
        self.operational_sources.thread_presented(self)
        self.goal_source.presentation_changed(self.goal_observation)
        self.dispatch_sync(presentation)

    def defer_agent_start(self) -> None:
        self.screen.frame_presentation.defer(self, self._start_agent)

    def consumed(self, message: CoreEventMessage) -> None:
        """The conversation handled the agent's publication; it stops bubbling here."""
        message.stop()

    def agent_surface(self, events):
        """Textual receives its agent's events through its message pump and mounts their
        widgets (`AttachedSurfaceBinding`)."""
        return AttachedSurfaceBinding(self, events)

    def keyboard_scopes(self) -> tuple[DeclaredWidgetActions, ...]:
        """The conversation owns its persistent reader and composer key targets."""
        return (self, self.window, self.prompt)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.layers = ("base", "prompt", "float")

    BLANK = True
    MAX_LIVE_BLOCKS = 32
    BINDING_GROUP_TITLE = "Conversation"

    window = getters.query_one(Window)
    cursor = getters.query_one(CursorContainer)

    # ---- BoundViewHost: Textual draws the blocks as mounted children ----

    @property
    def live_blocks(self) -> tuple[Widget, ...]:
        return tuple(self.contents.children)

    def retire_blocks(self, blocks):
        return self.transcript.retire_presentations(self.contents, self.output, blocks)

    def protected_blocks(self, candidates):
        return protected_presentations(candidates, (*self.screen._interaction_widgets(), *self.cursor_block.endpoints))

    def blocks_in_viewport(self, candidates) -> bool:
        # A hidden tab has no exposed viewport. Never request offscreen geometry
        # (which could rebuild the whole scene) to decide retirement.
        if not self.screen.is_current:
            return False
        visible = self.screen._compositor.published_widgets
        viewport = self.window.published_viewport
        return any(widget in visible and viewport.overlaps(visible[widget][0]) for widget in candidates)

    def show_draft(self, draft, identity) -> None:
        DRAFT_PRESENTATION.project_value(draft, self.cli_draft, identity)

    def clear_draft(self) -> None:
        self.cli_draft.clear()

    def empty_history(self, notification_view=None) -> TranscriptHistory:
        return TranscriptHistory.empty(
            view=self,
            notification_view=self.contents if notification_view is None else notification_view,
        )

    def later_history(self, page, source, conversation_order: int) -> TranscriptHistory:
        later = TranscriptHistory(page, source, view=self, notification_view=self.contents,
                                  source_state=LiveTranscript())
        later.conversation_order = conversation_order
        return later

    def mount_history(self, history, *, before=None):
        return self.contents.mount(history, before=before)

    def remove_history(self, history):
        return history.remove()

    def after_refresh(self, callback) -> None:
        self.call_after_refresh(callback)

    def join_completion(self, completion) -> None:
        AwaitComplete(completion).call_when_ready(self)

    def on_native_pump(self) -> bool:
        return asyncio.current_task() is self.task

    async def native_applied(self) -> bool:
        pump = self.task
        applied = asyncio.get_running_loop().create_future()

        def complete() -> None:
            if not applied.done():
                applied.set_result(None)

        if not self.call_later(complete):
            return False
        try:
            await asyncio.wait((applied, pump), return_when=asyncio.FIRST_COMPLETED)
            return applied.done()
        finally:
            applied.cancel()

    def start_publication(self, task, *, exclusive: bool):
        kind = WindowPublicationWork if exclusive else SourcePublicationWork
        return kind.start(self, task)

    def cancel_publications(self):
        return (*WindowPublicationWork.cancelled_work(self), *SourcePublicationWork.cancelled_work(self))

    def current_publication(self):
        return get_current_worker()

    def view_painted(self) -> None:
        self.retire_loading_splash()
        self.query_ancestor(SessionView).history_painted()

    def refresh_session_summary(self) -> None:
        self.query_one(SessionDetails)._refresh_summary()

    async def present_submission_error(self, detail: str) -> None:
        await self.post(StopReasonNote(INTERNAL_EROR.replace("$ERROR", detail)))

    def painted_read(self, acknowledge: Callable[[TranscriptCursor], PaintedRead]) -> PaintedRead:
        """Decide before constructing a worker or opening a read/write context."""
        if not self.is_mounted or self.visible_categories != all_categories():
            return NothingToRead()
        window = self.window
        if not window.follows_tail:
            return NothingToRead()
        if any(history.blocks_visible_read for history in window.histories):
            return NothingToRead()
        read_at = self.transcript.displayed_cursor.read_position()
        return NothingToRead() if read_at is None else acknowledge(read_at)

    def watch_visible_categories(
        self,
        previous: frozenset[type[MessageCategory]],
        selected: frozenset[type[MessageCategory]],
    ) -> None:
        # The reader stays on the message they are reading; when the new
        # selection hides it, on the next message still shown.
        window = self.window
        window.keep_reader()
        self.navigation.clear()
        for block in self.contents.children:
            block.apply_message_filter(selected)
        screen = self.screen
        screen.selections = {
            widget: selection
            for widget, selection in screen.selections.items()
            if all(node.display for node in widget.walk_ancestors(with_self=True))
        }

    def remember_tool_expansion(self, tool_id: str, expanded: bool) -> None:
        """Retain bounded manual disclosure state across canonical transcript remounts."""
        self.tool_expansions.pop(tool_id, None)
        self.tool_expansions[tool_id] = expanded
        if len(self.tool_expansions) > 512:
            del self.tool_expansions[next(iter(self.tool_expansions))]

    @property
    def agent_title(self) -> str:
        return self.query_ancestor(SessionScope).display_name

    def insert_path_into_prompt(self, path: Path) -> None:
        if not path.is_relative_to(self.project_path.path):
            # Paths outside the project have no prompt reference.
            self.app.bell()
            return
        insert_path_text = str(path.relative_to(self.project_path.path))

        insert_text = (
            f'@"{insert_path_text}"'
            if " " in insert_path_text
            else f"@{insert_path_text}"
        )
        self.prompt.prompt_text_area.insert(insert_text)
        self.prompt.prompt_text_area.insert(" ")

    def watch_project_path(self, path: Checkout) -> None:
        self.publish_core(core_events.SessionPathChanged(str(path)))

    async def sync_project_path(self, path: Checkout) -> None:
        """Apply the owner's project to every cwd-bound part of this view."""
        self.project_path = path
        self.working_directory = str(path)
        self.project_data_path = paths.get_project_data(path)
        self.input_histories.bind_project(self.project_data_path)
        await self.change_shell_directory(str(path))
        await self.agent_binding.project_changed(path.path)

    def sync_working(self) -> None:
        self.throbber_above.sync()

    def _turn_changed(self, owner: TurnOwner) -> None:
        self.sync_working()
        for prompt in self.query(Prompt):
            prompt.sync_turn()
        for details in self.query(OperationalSessionDetails):
            details.sync_turn()
        self.refresh_bindings()

    @on(ObservedThreadActivity.Changed)
    def _observed_activity_changed(self, event: ObservedThreadActivity.Changed) -> None:
        event.stop()
        self.sync_working()
        for prompt in self.query(Prompt):
            prompt.sync_session()

    def starts_typing(self, event: events.Key) -> bool:
        """A key typed in the window that starts a prompt."""
        character = event.character or ""
        return (
            not self.prompt.prompt_text_area.editing_mode.modal
            and event.is_printable
            and (character.isalnum() or character in "$/!")
        )

    def start_typing(self) -> None:
        """Focus moves now, not after the queued keys: the rest of a burst follows it."""
        target = self.prompt.typing_target
        if target is not None:
            self.screen.set_focus(target, scroll_visible=False)

    def retire_loading_splash(self) -> None:
        """The composed splash is consumed once when saved history paints or fails."""
        splashes, self._thread_loading = self._thread_loading, ()
        for splash in splashes:
            splash.remove()

    def compose(self) -> ComposeResult:
        with AgentWindow():
            with ContentsGrid():
                yield CursorContainer()
                with ConversationContents() as contents:
                    yield self.empty_history(contents)
                    yield from self._thread_loading
                    yield self.cli_draft
        yield Flash()
        with PromptStack():
            self.thread_activity = OperationalSessionDetails(
                self,
                transcript=self.transcript,
                history=NativeHistory().data_bind(
                    status=Conversation.native_history_status
                ),
                delivery=InputDeliveryBar().data_bind(
                    delivery=Conversation.input_delivery,
                ),
            )
            self.refresh_thread_status()
            yield self.throbber_above
            yield self.thread_activity
            prompt = self.operational_sources.prompt(self).data_bind(
                project_path=Conversation.project_path,
                working_directory=Conversation.working_directory,
                agent_info=Conversation.agent_info,
                agent_binding=Conversation.agent_binding,
                model_history_scope=Conversation.model_history_scope,
                status=Conversation.status,
            )
            # A retained editor is installed before Prompt.on_mount can apply a
            # profile. Returning to a tab must not spawn a throwaway Neovim.
            prompt.initial_editing_mode = self.query_ancestor(SourcesScope).initial_editing_mode
            self.goal_bar: GoalBar = GoalBar(self, prompt=prompt)
            yield self.goal_bar
            yield prompt

    @on(ShellTerminal.Interrupt)
    async def on_shell_terminal_terminate(self, event: ShellTerminal.Terminate) -> None:
        if not event.terminal.is_finalized:
            await self.shell.interrupt()
            self.navigation.clear()
            self.feedback.flash("Command interrupted", style="success")

    def check_directory(self) -> None:
        """A finished turn or command may have changed the project's files."""
        self.prompt.project_directory_updated()
        self.publish_core(input_events.ProjectDirectoryUpdated())

    @on(Terminal.Finalized)
    def on_terminal_finalized(self, event: Terminal.Finalized) -> None:
        """A finished command may have changed the project's files."""
        self.check_directory()

    @on(Terminal.LongRunning)
    def on_terminal_long_running(self, event: Terminal.LongRunning) -> None:
        terminal = event.terminal
        if not terminal.allow_focus() or terminal.has_focus:
            return
        if not terminal.state.buffer.is_blank:
            self.feedback.flash("Press [b]ctrl+f[/b] to focus command", style="default")

    @on(Terminal.AlternateScreenChanged)
    def on_terminal_alternate_screen_(
        self, event: Terminal.AlternateScreenChanged
    ) -> None:
        """A terminal enabled or disabled alternate screen."""
        if event.enabled:
            event.terminal.focus()
        else:
            self.focus_prompt()

    @on(events.DescendantFocus, "Terminal")
    def on_terminal_focus(self, event: events.DescendantFocus) -> None:
        self.feedback.flash("Press [b]escape[/b] [i]twice[/] to exit terminal", style="success")

    @on(events.DescendantBlur, "Terminal")
    def on_terminal_blur(self, event: events.DescendantFocus) -> None:
        self.focus_prompt()

    @on(messages.Flash)
    def on_flash(self, event: messages.Flash) -> None:
        event.stop()
        self.feedback.flash(event.content, duration=event.duration, style=event.style)

    @property
    def cursor_block(self) -> ConversationEntry | AbsentEntry:
        return self.navigation.current

    def draws_user_message(self, sent) -> bool:
        return self.transcript.binding.history.draws(sent)

    async def _apply_session_name(self, name: str) -> None:
        await self.agent_binding.set_session_name(name)
        self.publish_core(core_events.SessionTitleChanged(name))

    async def rename_session(self, name: str) -> None:
        """Apply an explicit user- or agent-provided title to this session."""
        self._auto_title_eligible = False
        await self._apply_session_name(name)

    @handles(core_events.SessionInfoUpdate)
    async def on_session_info_update(self, event: core_events.SessionInfoUpdate) -> None:
        self._auto_title_eligible = False
        self.publish_core(core_events.SessionThreadTitle(event.title or ""))

    @handles(AgentFail)
    async def on_agent_fail(self, event: AgentFail) -> None:
        self.retire_loading_splash()
        self.turns.finish_client()
        self._agent_fail = True
        self.prompt.sync_session()
        for details in self.query(OperationalSessionDetails):
            details.sync_turn()
        self.app.show_error(event.message, "Agent failure")

        self.launch.publish_usage(
            self.app.application.publish_usage,
            "agent-session-error",
            message=event.message,
            details=event.details,
        )

        await self.agent_binding.session_disposition.present_failure(
            event, self
        )

    @work
    @handles(input_events.ChangeMode)
    async def on_change_mode(self, event: input_events.ChangeMode) -> None:
        await self.set_mode(event.mode_id)

    @handles(input_events.ProviderLogin)
    def on_provider_login(self, event: input_events.ProviderLogin, message: CoreEventMessage) -> None:
        message.stop()
        self.provider_login()

    @property
    def has_turn_work(self) -> bool:
        return self.turn_busy or bool(self.submissions.queued_inputs)

    @work(group="provider-login", exclusive=True)
    async def provider_login(self) -> None:
        agent = self.agent_binding
        methods = agent.presentation.auth_methods
        if not methods:
            self.feedback.flash("This agent has not advertised any login methods", style="error")
            return
        method_id = await ContextMenu.choose(
            self.screen,
            self.prompt.region,
            "Connect a provider",
            [(method.id, method.name) for method in methods],
        )
        if not method_id:
            self.prompt.focus()
            return
        method = next(method for method in methods if method.id == method_id)
        try:
            if isinstance(method, acp_protocol.TerminalAuthMethod):
                command = agent.command
                if not command:
                    raise ValueError("This agent has no configured login program")
                arguments = method.args or []
                command = command + (" " + shlex.join(arguments) if arguments else "")
                code = await self.app.push_screen_wait(
                    ActionModal(
                        CatalogCommandAction.bind(
                            "login", Command(method.name, command)
                        ),
                        agent.definition,
                        command,
                        env=method.env or {},
                        cwd=str(self.project_path),
                    ),
                    mode="workspace",
                )
                if code != 0:
                    return
                while self.has_turn_work or agent.presentation.prompt_in_flight:
                    await asyncio.sleep(0.1)
                self.prompt.disabled = True
                async def prepare_login():
                    await self.prune_window(0, 0)
                    self.output.boundary()

                await agent.prepare_login(prepare_login)
                await agent.session.reconnect_after_login()
            else:
                await agent.session.authenticate(method_id)
            self.feedback.flash(
                "Provider login finished; model catalogue refreshed", style="success"
            )
        finally:
            for prompt in self.query(Prompt):
                prompt.disabled = False
                prompt.focus()

    def flash_model_changed(self, model_name: str, thinking: str) -> None:
        self.feedback.flash(
            Content.from_markup(
                "Model [b]$model[/] · thinking [b]$level",
                model=model_name,
                level=thinking,
            ),
            style="success",
        )

    @work
    @handles(ChangeConfiguration)
    async def on_change_configuration(self, event: ChangeConfiguration) -> None:
        await self.apply_configuration_change(event)

    @work
    @handles(ChangeModel)
    async def on_change_model(self, event: ChangeModel) -> None:
        await self.apply_model_change(event)

    def take_input(self, event: input_events.UserInputSubmitted) -> None:
        super().take_input(event)
        self.publish_core(event)

    def queue_controls_changed(self) -> None:
        """The composer's delivery controls moved; the goal bar redraws its separators."""
        self.goal_bar._queue_separator_update()

    def before_turn_settle(self) -> None:
        self._agent_activity_boundary.reset()

    async def before_turn_boundary(self) -> None:
        pending_loading, self._loading = self._loading, None
        if pending_loading is not None and pending_loading.is_attached:
            await pending_loading.remove()

    def after_turn_boundary(self) -> None:
        self.check_directory()
        self._turn_count += 1

    async def present_stop_note(self, text: str) -> None:
        await self.post(StopReasonNote(text))

    @on(Menu.OptionSelected)
    async def on_menu_option_selected(self, event: Menu.OptionSelected) -> None:
        event.stop()
        await event.command.run(event.menu)
        self.call_after_refresh(self.cursor.refresh)

    @handles(CurrentWorkingDirectoryChanged)
    def on_current_working_directory_changed(self, event: CurrentWorkingDirectoryChanged) -> None:
        if not self.shell_directory_pending:
            self.working_directory = str(Path(event.path).resolve().absolute())

    @on(TerminalTool.Projection)
    async def on_terminal_projection(self, message: TerminalTool.Projection) -> None:
        message.stop()
        await message.binding.present_terminal(message, self)

    @handles(core_events.UpdateStatusLine)
    async def on_update_status_line(self, event: core_events.UpdateStatusLine) -> None:
        # The shared widget can receive a queued status message after its
        # source changes. The selected Agent owns the measured value.
        self.agent_binding.refresh_context(self)

    @handles(core_events.RejectedSessionUpdate)
    async def on_rejected_session_update(self, event: core_events.RejectedSessionUpdate) -> None:
        self.output.boundary()
        await self.post(
            ErrorNote(
                Content.styled("Invalid ACP update rejected", "$text-error"),
            )
        )

    @handles(CursorPresentation)
    def on_private_native_cursor_update(
        self, update: CursorPresentation, message: CoreEventMessage
    ) -> None:
        message.stop()
        if message.event.sequence <= self._private_cursor_sequence:
            return
        self._private_cursor_sequence = message.event.sequence
        self.native_history_status = update.status

    @handles(McpClientAcknowledgementUpdate)
    async def on_mcp_client_status(
        self, update: McpClientAcknowledgementUpdate, message: CoreEventMessage
    ) -> None:
        """Show the MCP server summary only within the active turn it describes."""
        if self._mcp_live_note:
            return  # The package emits at most one server summary per turn.
        rows = update.acknowledgement.servers
        summary = (
            "; ".join(
                f"{row.id}[{row.scope}] {row.state.declared_name} calls={row.calls.declared_name}"
                f" tools={row.tools} resources={row.resources} prompts={row.prompts}"
                for row in rows
            )
            or "no approved servers"
        )
        self.output.boundary()
        self._mcp_live_note = Note(
            Content.styled(
                f"MCP live (this turn, not a grant): {summary}", "$text-muted"
            ),
        )
        await self.post(self._mcp_live_note)

    async def turn_settled(self) -> None:
        await self._clear_mcp_live()
        self._agent_activity_boundary.reset()

    def goal_changed_from(self, publisher: object) -> None:
        self.goal_observation.invalidate_from(publisher)

    async def present_started_user_input(self, started) -> None:
        await self.post(UserInput(started.text, claim=StartedInputClaim(started),
                                  headers=(self.thread_identity.speaker().input(time()),)))

    def coordination_synced(self) -> None:
        self.on_composer("session", lambda prompt: prompt.sync_session())

    async def present_turn_cancelled(self, feedback: str) -> None:
        await self.post(StopReasonNote(f"## Turn cancelled\n\n{feedback}"))

    async def _clear_mcp_live(self) -> None:
        if self._mcp_live_note is not None:
            await self._mcp_live_note.remove()
            self._mcp_live_note = None

    @handles(core_events.McpClientStopped)
    async def on_mcp_client_stopped(self, event: core_events.McpClientStopped) -> None:
        await self._clear_mcp_live()

    _active_plan: ConversationPlan | None = None

    @handles(core_events.Plan)
    async def on_acp_plan(self, event: core_events.Plan) -> None:
        last = next(reversed(self.contents.children), None)
        if self._active_plan is last and self._active_plan is not None:
            self._active_plan.entries = event.entries
        else:
            plan = ConversationPlan(event.entries)
            self._active_plan = plan
            await self.post(plan)

    async def set_mode(self, mode_id: str) -> None:
        agent = self.agent_binding
        error = await agent.set_mode(mode_id)
        if agent is not self.agent_binding:
            return
        if error is not None:
            self.app.show_error(error, "Set Mode")
        elif (mode := agent.current_mode) is not None:
            self.feedback.flash(
                Content.from_markup("Mode changed to [b]$mode", mode=mode.name),
                style="success",
            )

    @handles(input_events.HistoryMove)
    async def on_history_move(self, event: input_events.HistoryMove, message: CoreEventMessage) -> None:
        message.stop()
        history = self.input_histories.history(event.history_kind)
        entry = await history.navigate(event.direction, event.body)
        history.present(self.prompt, entry)

    @work
    async def request_permissions(self, request) -> None:
        await request.present(self)

    def ask(
        self,
        options: list[Answer],
        title: str = "",
        get_content: Callable[[], Widget] | None = None,
        callback: Callable[[Answer], None] | None = None,
    ) -> Ask:
        """Replace the prompt with a dialog to ask a question

        Args:
            question: Question to ask or empty string to omit.
            options: A list of (ANSWER, ANSWER_ID) tuples.
            callback: Optional callable that will be invoked with the result.
        """

        self.agent_info

        if self.agent_title:
            notify_title = f"[{self.agent_title}] {title}"
        else:
            notify_title = title
        notify_message = "\n".join(f" • {option.text}" for option in options)
        self.app.input_attention.notify(
            notify_message, title=notify_title, sound="question"
        )

        ask = Ask(title, options, get_content, callback)
        self.prompt.enqueue_ask(ask)
        return ask

    def open_dialog(self, spec, callback=None) -> None:
        """Show a structured interactive dialog in the prompt area."""
        title = f"[{self.agent_title}] {spec.title}" if self.agent_title else spec.title
        self.app.input_attention.notify(
            spec.message or spec.title,
            title=title or "Input requested",
            sound="question",
        )
        self.prompt.present_dialog(spec, callback)

    def retract_dialog(self, spec) -> None:
        """Withdraw `spec` if it is still the active dialog."""
        self.prompt.remove_dialog(spec)

    def flash_content(self, text: str) -> Content:
        """As plain content: a `Static` given a string reads markup in it."""
        return Content(text)

    def open_team(self, teammate: str) -> None:
        self.app.push_screen(TeamPage(teammate))

    def open_model_picker(self, state: ThreadModelState) -> ThreadModelPicker:
        dialog = ThreadModelChoiceDialog(state, self.model_history_scope)
        self.run_worker(partial(self.choose_thread_model, dialog), group="model-pick", exclusive=True)
        return dialog.selection

    async def choose_thread_model(self, dialog: ThreadModelChoiceDialog) -> None:
        picked = await self.app.push_screen_wait(dialog)
        if picked is not None and self.is_attached:
            await self.apply_thread_model_choice(picked)



    async def change_project(self, path: Path) -> None:
        await self.agent_binding.change_project(self, path)

    @property
    def can_compact(self) -> bool:
        return self.turns.owner.can_compact

    @property
    def turn_busy(self) -> bool:
        return self.turns.owner.busy

    def request_compaction(self, instructions: str | None) -> None:
        self.agent_binding.request_compaction(self, instructions)

    def about_markdown(self) -> str:
        return about.render(self.app.coordination_access.connection.location)

    async def post_markdown(self, markdown: str) -> None:
        await self.post(MarkdownNote(markdown))

    async def cancel_agent(self) -> None:
        await self.agent_binding.cancel()

    def close_session(self) -> None:
        if self.screen.id is not None:
            self.app.session_navigation.events.publish(session_requests.SessionClose(self.screen.id))

    def request_new_session(self, prompt: str) -> None:
        self.launch.request_new_session(self.app.session_navigation.events, self.working_directory, prompt)

    def command_target_scope(self) -> CommandTargetScope:
        return self.query_ancestor(CommandTargetScope)

    @work(group="command-catalog", exclusive=True)
    async def update_slash_commands(self) -> None:
        """Prepare choices only for the prompt that can actually paint them.

        Hidden sources keep their display resource and refresh on selection;
        command execution always reacquires current backend applicability.
        """
        if not self.is_attached:
            return
        source = self.query_ancestor(SessionScope)
        if not source.is_current:
            return
        catalog = await self.read_command_catalog()
        if self.is_attached and source.is_current:
            self.prompt.slash_commands = catalog.commands

    def command_navigation(self):
        return self.query_ancestor(NavigationScope).navigation_owner.navigation_context

    @handles(LinkContextChanged)
    async def _command_source_changed(self, event: LinkContextChanged) -> None:
        self.on_composer("refresh_commands", lambda prompt: prompt.slash_complete.refresh_commands())

    @handles(core_events.SessionSelected, core_events.OpenTabsChanged)
    async def _selected_commands_changed(self, event: core_events.SessionSelected | core_events.OpenTabsChanged) -> None:
        self.update_slash_commands()

    def transcript_binding(self) -> ViewBinding:
        """A native session publishes its transcript through this view."""
        return BoundView(self)

    @on(events.Mount)
    async def on_mount(self) -> None:
        self.transcript.bind(self)
        await self.initialize_view()

    def apply_layout_preferences(self) -> None:
        """Project the original settings without retaining their semantic values."""
        self.apply_column_layout()

    async def initialize_view(self) -> None:
        """Initialize the agent view, separate from the framework mount event."""
        self.apply_layout_preferences()
        self.trap_focus()
        self.prompt.focus()
        self.update_slash_commands()
        self.call_after_refresh(self.post_welcome)
        self.observe_core(self.app.saved_settings.events)
        self.observe_core(self.app.events)
        self.observe_core(self.app.coordination_access.events)
        self.refresh_thread_status()

        self.input_histories.shell.complete.add_words(
            self.app.settings.shell.allow_commands.split()
        )
        self.start_native_session()
        self.window.anchor()

    @handles(core_events.InputDispositionsChanged)
    async def on_input_dispositions_changed(self, event: core_events.InputDispositionsChanged) -> None:
        self.delivery_observation.invalidate()

    async def inspect_session(self) -> None:
        await self.delivery_observation.refresh()
        details = InputDeliveryDetails(
            log_path=self.agent_binding.presentation.log_path,
            load_history=self.delivery_observation.history,
            dismiss_history=self.delivery_observation.dismiss_history,
        )
        # A modal remains a view of the same backend snapshot, including later starts.
        def update_delivery(state) -> None:
            details.delivery = state

        def update_overview(value: str) -> None:
            details.overview_text = value

        update_delivery(self.input_delivery)
        shown = tuple(self.query(OperationalSessionDetails))
        for session_details in shown:
            update_overview(session_details.overview_text)
        self.app.push_screen(details)
        details.watch(self, "input_delivery", update_delivery)
        for session_details in shown:
            details.watch(session_details, "overview_text", update_overview)

    @handles(input_events.GoalControlActivated)
    async def on_goal_control(self, event: input_events.GoalControlActivated, message: CoreEventMessage) -> None:
        message.stop()
        await self.goal_controls.activate(event.action)

    @work(group="context-compaction")
    async def compact_context(self, instructions: str | None) -> None:
        """Keep processing owner notifications while compaction is in flight."""
        self.window.anchor()
        self.feedback.flash("Compaction requested")
        await self.agent_binding.compact_context(instructions)
        self.feedback.flash("Context compacted", style="success")

    def queue_evidence_changed(self) -> None:
        self.submissions.publish_pending()

    def open_queue_menu(self) -> None:
        self.app.push_screen(QueueInspection(self.submissions))

    @handles(PreferenceChanged)
    async def _settings_changed(self, event: PreferenceChanged) -> None:
        if SETTINGS.shell.allow_commands.matches(event.field):
            self.input_histories.shell.complete.add_words(
                self.app.settings.shell.allow_commands.split()
            )

    @work
    async def post_welcome(self) -> None:
        """Post any welcome content."""

    @on(events.MouseDown)
    def on_mouse_down(self, event: events.MouseDown) -> None:
        self._mouse_down_offset = event.screen_offset

    @on(events.Click)
    def on_click(self, event: events.Click) -> None:
        # A queued history click may arrive after its logical source retired.
        if not self.is_current_session:
            return
        if (
            self._mouse_down_offset is not None
            and event.screen_offset != self._mouse_down_offset
        ):
            return
        widget = event.widget

        if self.screen.get_selected_text():
            return
        if widget is None or widget.is_maximized:
            return
        if event.style.meta.get("@click") is not None:
            return
        try:
            widget.query_ancestor(Prompt)
        except NoMatches:
            pass
        else:
            return

        if self.navigation.select(widget):
            self.refresh_block_cursor(lambda cursor: cursor.show_clicked(self.window))

    # ---- TurnPresentation: the shared turn code's blocks, as Textual widgets ----

    @property
    def shows_live_output(self) -> bool:
        return self.is_attached

    def after_live_output(self, finish) -> None:
        self.call_later(finish)

    async def present_user_input(self, text: str) -> None:
        await self.post(UserInput(text, headers=(self.thread_identity.speaker().input(time()),)))

    def response_block(self, fragment: str, delivery) -> AgentResponse:
        return AgentResponse(fragment, delivery=delivery,
                             headers=(self.thread_identity.speaker().text(time()),))

    def thought_block(self, fragment: str) -> AgentThought:
        return AgentThought(fragment)

    async def show_live_block(self, block, stream) -> None:
        await self.post(block, new_block=False)

    async def present_error_note(self, message: str, details: str) -> None:
        if message:
            error = Content.assemble(
                Content.from_markup(message).stylize("$text-error"),
                " — ",
                Content(details.strip()).stylize("dim"),
            )
        else:
            error = Content(details.strip()).stylize("$text-error")
        await self.post(ErrorNote(error))

    async def present_help_note(self, markdown: str) -> None:
        await self.post(MarkdownNote(markdown))

    async def present_log_link(self, markdown: str) -> None:
        await self.post(AgentResponse(markdown, category=OtherCategory))

    async def post[WidgetType: Widget](
        self,
        widget: WidgetType,
        *,
        loading: bool = False,
        new_block: bool = True,
    ) -> WidgetType:
        """Post a widget to the converstaion.

        Args:
            widget: Widget to post.
            loading: Set the widget to an initial loading state?
            new_block: Start a new block?

        Returns:
            The widget that was mounted.
        """
        pending_loading, self._loading = self._loading, None
        if pending_loading is not None and pending_loading.is_attached:
            await pending_loading.remove()
        if new_block and not loading:
            self.output.boundary()
        if not self.contents.is_attached:
            return widget

        blocks = (
            (AgentActivityDivider(widget.message_category, widget), widget)
            if widget.starts_agent_activity(self._agent_activity_boundary)
            else (widget,)
        )
        for block in blocks:
            block.prepare_post(self.transcript)
        await self.contents.mount(*blocks)
        for block in blocks:
            await block.posted(self.transcript)

        widget.loading = loading
        self._require_check_prune = True
        self.call_after_refresh(self.check_prune)
        return widget

    async def check_prune(self) -> None:
        """Check if a prune is required."""
        if self._require_check_prune:
            self._require_check_prune = False
            low_mark = self.settings.ui.prune_low_mark
            high_mark = low_mark + self.settings.ui.prune_excess
            if self.transcript.readable:
                # Height pressure is not source evidence. Dropping the source
                # pager or an uncovered wire claim lets a later observation
                # recreate the same record as a new tail arrival.
                # Saved pages already have a bounded preparation owner. Only
                # the native tail consumes the live-block pressure allowance.
                live_height = (self.contents.virtual_size.height
                               - self.transcript.binding.history.outer_size.height)
                if live_height > high_mark:
                    self.transcript.require_commit()
            else:
                await self.prune_window(low_mark, high_mark)

    async def prune_window(self, low_mark: int, high_mark: int) -> None:
        """Remove older children to keep within a certain range.

        Args:
            low_mark: Height to aim for.
            high_mark: Height to start pruning.
        """

        assert high_mark >= low_mark

        contents = self.contents

        height = contents.virtual_size.height
        if height <= high_mark:
            return
        prune_children: list[Widget] = []
        bottom_margin = 0
        prune_height = 0

        if low_mark == 0:
            prune_children = list(contents.children)
        else:
            for child in contents.children:
                if not child.display:
                    prune_children.append(child)
                    continue
                top, _, bottom, _ = child.styles.margin
                child_height = child.outer_size.height
                prune_height = (
                    (prune_height - bottom_margin + max(bottom_margin, top))
                    + bottom
                    + child_height
                )
                bottom_margin = bottom
                if height - prune_height <= low_mark:
                    break
                prune_children.append(child)

        self.navigation.clear()
        self.cursor.refresh()
        contents.refresh(layout=True)

        if prune_children:
            await contents.remove_children(prune_children)

        self.call_later(self.window.anchor)

    def record_shell_input(self, command: str) -> None:
        """Append a sent shell command to this conversation's shell history, off the pump."""
        InputHistoryRecord.run_on(self, partial(self.input_histories.shell.record, command))

    def move_cursor(self, direction: CursorDirection) -> None:
        self.navigation.move(direction)
        self.refresh_block_cursor(lambda cursor: cursor.show_moved_to(self.window))


    @work
    async def cancel_turn(self, shortcut: str) -> None:
        if monotonic() - self._last_escape_time < 3:
            await self.agent_binding.cancel_turn(self)
            self._last_escape_time = 0.0
        else:
            self.feedback.flash(f"Press [b]{shortcut}[/] again to cancel agent's turn")
            self._last_escape_time = monotonic()

    def focus_prompt(self, reset_cursor: bool = True, scroll_end: bool = True) -> None:
        """Focus the prompt input.

        Args:
            reset_cursor: Reset the block cursor.
            scroll_end: Scroll t the end of the content.
        """
        if reset_cursor:
            self.navigation.clear()
            self.cursor.refresh()
        if scroll_end:
            self.jump_to_latest()
        self.prompt.focus()

    def jump_to_latest(self) -> None:
        self.window.jump_to_latest()
        self.transcript.binding.request(self.transcript)


    async def select_block(self) -> None:
        cursor = self.navigation.cursor
        for block in cursor.selected_widgets:
            commands = Menu.block_commands(cursor, cursor.get_block_menu())
            menu = Menu(self, block, commands, focus_owner=self.window)
            menu.offset = Offset(1, cursor.region.top(self.window.region.y))
            await self.mount(menu)
            menu.focus()

    def block_clipboard_text(self) -> str:
        return self.navigation.cursor.get_clipboard_text()

    def block_prompt_text(self) -> str:
        return self.navigation.cursor.get_prompt_text()

    def type_in_composer(self, text: str, prompt: Prompt) -> None:
        prompt.append(text)
        self.focus_prompt()

    def maximize_block(self) -> None:
        cursor = self.navigation.cursor
        if cursor.allow_maximize:
            cursor.maximize(self.screen)

    def export_block_to_svg(self) -> None:
        self.navigation.cursor.export_to_svg(self)

    def open_render_as_svg(self, size: Size, render: object) -> None:
        width, height = size
        console = Console(
            width=width,
            height=height,
            file=io.StringIO(),
            force_terminal=True,
            color_system="truecolor",
            record=True,
            legacy_windows=False,
            safe_box=False,
        )
        console.print(render)
        path = platformdirs.user_pictures_dir()
        svg_filename = generate_datetime_filename("Toad", ".svg", None)
        svg_path = os.path.expanduser(os.path.join(path, svg_filename))
        console.save_svg(svg_path)
        self.app.open_url(f"file:///{svg_path}")

    def refresh_block_cursor(self, show: Callable[[BlockCursor], None]) -> None:
        """Paint the cursor's new block; `show` scrolls for how the cursor got there."""
        self.cursor.refresh()
        self.navigation.cursor.present(self, show)
        self.refresh_bindings()

    def _present_block_cursor(
        self, cursor: BlockCursor, show: Callable[[BlockCursor], None]
    ) -> None:
        # A later prompt, tab or source event may already have moved the cursor
        # off this block.
        if not self.is_attached or self.is_leaving:
            return
        if self.is_current_session and self.navigation.cursor is cursor:
            show(cursor)
            self.cursor.refresh()
            self.refresh_bindings()

    prompt = getters.query_one(Prompt)

    feedback = getters.query_one(Flash)

    status: var[str | Content | RichText] = var("")

    thread_status: var[str | Content | RichText] = var("")

    """The thread's own status from its owner; a read-only block shows over it."""

    composer_block: var[str] = var("")

    """Why compose is held: a read-only saved view; empty when open."""

    def compute_status(self) -> str | Content | RichText:
        return self.composed_status()

    @property
    def active_composer(self) -> Prompt | None:
        return self.query_one_optional(Prompt)

    def workspace_views(self):
        return self.app.workspace_sessions if self.is_attached else None

    def release_pooled_composer(self, composer: Prompt) -> ComposerDraft:
        draft = composer.capture_composer_draft()
        if self.is_attached and composer.pool_alive():
            if (park := self.app.screen.query_one_optional(ComposerPark)) is not None:
                composer.reparent(park)
        return draft

    def can_refresh_composer(self) -> bool:
        return self.is_attached

    def show_send_failure(self, text: str) -> None:
        self.feedback.flash(text, style="error")

    def record_input(self, text: str) -> None:
        InputHistoryRecord.run_on(self, partial(self.input_histories.prompt.record, text))

    def run_submission(self, send: Callable[[], Awaitable[None]]) -> Worker[None]:
        return self.run_worker(send, group=ConversationSubmission.group)
