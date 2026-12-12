"""Wire conversation cursors, pages, observations, and page buffer."""

import asyncio
from abc import ABC
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import ClassVar

from agent_comms.messaging.historical_wire import (
    ConversationObservation,
    ConversationRevision,
    UnobservedConversation,
)
from agent_comms.messaging.message_page import MessagePage, MessagePageRequest
from agent_comms.messaging.message_reference import MessageReference
from agent_comms.messaging.messages import Message
from agent_comms.messaging.notification_reads import LiveNotificationRead
from agent_comms.messaging.page_traversal import (
    LiveCursor,
    NewerTraversal,
    OlderTraversal,
    PageCursor,
)
from agent_comms.projects.checkouts import Checkout
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.sidebar import (
    CommsConversationRevisionTool,
    CommsConversationSnapshotTool,
    CommsMarkPageReadTool,
)
from agent_comms.ui_model.observation import ReadNotifications
from agent_comms.ui_model.sidebar import ChannelRowModel
from metaclass_registry.mro_dispatch import handles
from toad.client.connection import CoordinationAccess, Observation
from toad.client.conversation import ConversationKind
from toad.client.conversation_capabilities import ConversationSource
from toad.client.fragment_parts import MessageShown
from toad.client.fragments import EvidencedFragment
from toad.client.history_preparation import PageRequest
from toad.client.history_reads import PaintedRead, ReadWork
from toad.client.history_state import (
    LatestReplacementViewportRequest,
    PreparedPageViewportRequest,
    ReplacementViewportRequest,
)
from toad.client.message_file_links import PageFiles
from toad.client.prepared_page import DrawnPage, PreparedTranscriptPage
from toad.client.prepared_pages import (
    ReplaceablePageSource,
    RetainedPageWork,
    SavedHistory,
    SourceObservation,
    SourcePageWork,
    Unchanged,
)
from toad.client.reader_position import LatestPosition
from toad.client.submission import (
    BusDestination,
    ComposeAccess,
    SubmissionOwner,
    SubmissionStart,
    SubmittedText,
)
from toad.core.projection import MroProjection
from toad.message_rows import MessageRow, WireMessageStyle
from toad.submission_queue import BusQueueSource
from toad.target_commands import TargetContext
from toad.work_preparation import PreparationScope


@dataclass(frozen=True)
class WireCut(ABC):
    """A place between two wire messages, where a page begins or ends."""

    cursor: PageCursor

    def same_position(self, other: WireCut) -> bool:
        return self == other

    def older(self) -> OlderTraversal:
        return self.cursor.older()

    def newer(self) -> NewerTraversal:
        return self.cursor.newer()

    # Whether a page read from this cut depends on how far the bus has grown.
    bounded: ClassVar[bool]

    def page_work(
        self, scope: PreparationScope, loader: WireSource, through: WireCut, request: PageRequest,
    ) -> WirePageWork:
        """Build the work reading a page from this cut; fixed cuts retain their prepared pages."""
        return RetainedWirePageWork(scope, loader, through, request)


@dataclass(frozen=True)
class BeforeMessage(WireCut):
    """Just before the message Core's cursor names; earlier messages never change."""

    bounded = False


@dataclass(frozen=True)
class AfterMessage(WireCut):
    """Just after the message Core's cursor names."""

    bounded = True

    def accepts(self, current: MessagePage, incoming: MessagePage) -> bool:
        return incoming.same_display(current)

    def advanced_source(self, current: MessagePage, incoming: MessagePage) -> MessagePage:
        return current

    def observed(self) -> AfterMessage:
        return self

    def requires_read(self) -> bool:
        return False


@dataclass(frozen=True)
class AfterSequence(AfterMessage):
    """After everything the bus held up to a sequence number, whoever it was for.

    The end of the conversation is read from here: each read is a new answer.
    """

    cursor: LiveCursor

    def page_work(
        self, scope: PreparationScope, loader: WireSource, through: WireCut, request: PageRequest,
    ) -> WirePageWork:
        return WirePageWork(scope, loader, through, request)

    def older(self) -> OlderTraversal:
        return OlderTraversal(LiveCursor(self.cursor.sequence + 1))


@dataclass(frozen=True)
class NothingRead(AfterSequence):
    """Where the placeholder drawn before the first read ends.

    It reads like the start of the bus but never equals a cursor Core answered,
    so even an empty bus is read once instead of taken as already drawn.
    """

    cursor: LiveCursor = field(default_factory=lambda: LiveCursor(0))

    def accepts(self, current: MessagePage, incoming: MessagePage) -> bool:
        return True

    def advanced_source(self, current: MessagePage, incoming: MessagePage) -> MessagePage:
        return incoming

    def observed(self) -> AfterSequence:
        return AfterSequence(self.cursor)

    def requires_read(self) -> bool:
        return True


@dataclass(frozen=True)
class WirePage:
    """One page as the line history pages it; `source` is Core's page with its read evidence."""

    events: tuple[Message, ...]
    before: BeforeMessage | None
    after: AfterMessage
    has_older: bool
    has_newer: bool
    source: MessagePage

    @classmethod
    def unread(cls) -> WirePage:
        """The declared unread cursor carries an empty, unscoped placeholder."""
        return cls((), None, NothingRead(), False, False, MessagePageRequest.empty)

    def accepts(self, page: MessagePage) -> bool:
        """An initial placeholder accepts its first scope; Core compares actual pages."""
        return self.after.accepts(self.source, page)

    def advanced(self, interval: WirePage, *, older: bool) -> WirePage:
        """An empty interval advances its cut and establishes the first Core page.

        Existing fragments retain their original page evidence; a placeholder
        must adopt the actual empty Core page rather than remain unobserved.
        """
        source = self.after.advanced_source(self.source, interval.source)
        return (
            replace(self, before=interval.before, after=self.after.observed(),
                    has_older=interval.has_older, source=source)
            if older
            else replace(self, after=interval.after, has_newer=interval.has_newer, source=source)
        )


class PreparedWirePage(PreparedTranscriptPage):
    """Wire intervals preserve Core's original display page when advanced empty."""

    def advance_empty(self, prepared: PreparedTranscriptPage, older: bool) -> None:
        self.page = self.page.advanced(prepared.page, older=older)


@dataclass(frozen=True, eq=False)
class WireSource(MroProjection[SourceObservation], BusQueueSource, ConversationSource):
    """One conversation as one viewer reads it from Core, and how its messages are styled.

    A page read to the newest messages is short so that it is drawn at once;
    every other read takes a whole transport page.
    """

    root: Path
    conversation: ConversationKind
    project: Checkout
    me: str
    style: WireMessageStyle
    access: CoordinationAccess = field(kw_only=True)
    fixed_core: CoreAccess | None = field(default=None, kw_only=True)
    fragments: type[EvidencedFragment] = field(kw_only=True)
    tail_limit: int = 20
    page_limit: int = 80

    @property
    def core(self) -> CoreAccess:
        """The live CoreAccess: explicit override when supplied (unit tests), else resolved
        from the current Observation so opening a view during a disconnect never fails in
        `__init__` and reconnecting automatically picks up the fresh CoreAccess."""
        return self.fixed_core if self.fixed_core is not None else self.access.observation.observed().core

    def listed_channel(self, name: str) -> ChannelRowModel | None:
        if self.fixed_core is not None:
            return None
        return self.access.observation.observed().listed_channel(name)

    def observe(self, seen: ConversationObservation) -> SourceObservation:
        """The observed state owns how changed or unchanged history is drawn."""
        return self.project_value(seen)

    @handles(UnobservedConversation)
    def _observe_initial(self, _seen: UnobservedConversation) -> SourceObservation:
        """Initial open reads revision and the newest bounded page in one Core round trip."""
        snapshot = self.core.call(CommsConversationSnapshotTool(
            conversation=self.conversation.retained_target(),
            project=self.project,
            limit=self.tail_limit,
        ))
        high = AfterSequence(snapshot.revision.latest_sequence)
        return InitialWireObservation(snapshot.revision, high, self._prepare_page(snapshot.page, high))

    @handles(ConversationRevision)
    def _observe_incremental(self, seen: ConversationRevision) -> SourceObservation:
        revision = self.core.call(CommsConversationRevisionTool(
            conversation=self.conversation.retained_target(), project=self.project, seen=seen))
        if revision == seen:
            return Unchanged()
        high = AfterSequence(revision.latest_sequence)
        # Core's display view owns which stores can replace this reading.
        # Notification/read/activity writes do not require a page to learn that.
        observation = ReplacedWireObservation if revision.display_changed_since(seen) else GrowingWireObservation
        return observation(revision, high)

    def _prepare_page(self, page: MessagePage, through: AfterSequence) -> PreparedWirePage:
        # A re-read message starts from its last known notifications, never from
        # "Checking": the answer that follows then changes nothing it has to redraw.
        scope = ReadNotifications(str(self.root), LiveNotificationRead(()),
                                  display=page.selection.notification_identity)
        files = PageFiles.from_page(
            str(self.root),
            page.files,
            (
                (reference, MessageRow(message, self.me).file_reader)
                for message in page.messages for reference in message.live_references()
            ) if page.files else (),
        )
        fragments = tuple(
            self.fragments.of(message, shown=MessageShown(
                style=self.style,
                status=self.access.notification_status(scope, message.role.notification_references(message))),
                evidence=evidence, reader=self.me, page=page, files=files.of(message.reference))
            for message, evidence in page.message_evidence()
        )
        wire = WirePage(
            page.messages,
            BeforeMessage(page.messages[0].view_cursor) if page.messages else None,
            AfterMessage(page.messages[-1].view_cursor) if page.has_newer and page.messages else through.observed(),
            page.has_older and bool(page.messages),
            page.has_newer and bool(page.messages),
            page,
        )
        return PreparedWirePage.measured(wire, fragments)

    def read(self, request: PageRequest[WireCut], through: AfterSequence) -> PreparedTranscriptPage:
        """Read the page a request names, never past `through`, as fragments to draw."""
        page = request.end.wire_page(self, request.cursor, through)
        return self._prepare_page(page, through)

    def restyled(self, style: WireMessageStyle) -> WireSource:
        return replace(self, style=style)


@dataclass(frozen=True)
class RestyledViewportRequest(ReplacementViewportRequest):
    loader: WireSource

    def source(self, owner):
        return WirePageBuffer(
            self.loader, owner.page_source.through, owner.page_source.runtime,
            revision=owner.page_source.revision, fragments=owner.page_source.fragments,
        )


@dataclass(frozen=True)
class ObservedViewportRequest(ReplacementViewportRequest):
    observation: WireObservation
    animates_arrivals: ClassVar[bool] = True

    def source(self, owner):
        source = owner.page_source.replacement(self.observation.through)
        source.revision = self.observation.revision
        return source


@dataclass(frozen=True)
class InitialObservedViewportRequest(ObservedViewportRequest, PreparedPageViewportRequest[PreparedWirePage]):
    """Initial snapshot already carries the newest page; publish it with zero second RPC."""

    animates_arrivals: ClassVar[bool] = False


@dataclass(frozen=True)
class WireObservation(SourceObservation):
    revision: ConversationRevision
    through: AfterSequence


@dataclass(frozen=True)
class InitialWireObservation(WireObservation):
    initial: PreparedWirePage

    async def apply(self, history, source: ReplaceablePageSource) -> bool:
        return await history.show_newest(
            InitialObservedViewportRequest(
                LatestPosition.hold(history.window), initial=self.initial, observation=self,
            )
        )


class ReplacedWireObservation(WireObservation):
    async def apply(self, history, source: ReplaceablePageSource) -> bool:
        return await history.show_newest(ObservedViewportRequest(LatestPosition.hold(history.window), self))


class GrowingWireObservation(WireObservation):
    async def apply(self, history, source) -> bool:
        if not history.undrawn:
            published = await history.extend(self.through)
        else:
            history.extend_source(self.through)
            published = await super().apply(history, source)
        if published and history.page_source is source:
            source.revision = self.revision
        return published


@dataclass(frozen=True)
class WirePageWork(SourcePageWork[WireCut]):
    """Read one wire page off the UI thread; `loader` is the WireSource."""

    def _read_and_finish(self, key):
        prepared = self.loader.read(self.request, self.through)
        return self.finish_result(key, prepared)

    async def execute(self, runtime, key):
        result = await runtime.run_thread(self._read_and_finish, key)
        if self.scope.closed:
            raise asyncio.CancelledError
        return result


@dataclass(frozen=True)
class RetainedWirePageWork(RetainedPageWork[WireCut], WirePageWork):
    """Wire page read retained in PreparationRuntime for reuse by later readers."""


@dataclass(frozen=True)
class ChannelDestination(BusDestination):
    """A channel or inbox page: shown while its view still reads this conversation from this
    root. A page reader the view replaces (a refresh, the next page) still shows it."""

    view: object

    def shown(self) -> bool:
        return self.view.shows(self.root, self.conversation)

    async def presented(self, sent: MessageReference) -> None:
        await self.view.show_sent(sent)


class WirePageBuffer(SavedHistory):
    """The line history's page reader over a wire source."""

    loader: WireSource

    def read_task(self, request: PageRequest) -> WirePageWork:
        """WireSource prepares its fragments; wire work needs no transcript renderer."""
        return request.cursor.page_work(self.scope, self.loader, self.through, request)

    def __init__(self, *args, revision: ConversationObservation, **kwargs):
        super().__init__(*args, **kwargs)
        self.revision = revision

    def replacement(self, through) -> WirePageBuffer:
        return type(self)(self.loader, through, self.runtime,
                          revision=self.revision, fragments=self.fragments)

    def reads_from(self, root: str | Path) -> bool:
        return Path(self.loader.root) == Path(root)

    def uses_observation(self, observation: Observation) -> bool:
        return observation.observes(self.loader.root)

    async def route_is_current(self) -> bool:
        if self.closed:
            return False
        access = self.loader.access
        return await access.connection.holds_async(self.runtime, access, self.loader.root)

    def route_replaced(self) -> bool:
        if self.closed:
            return False
        access = self.loader.access
        return access.connection.route_replaced(access, self.loader.root)

    def status_thread(self, access):
        return self.loader.conversation.status_thread(self.loader.root, access)

    def refresh_identity(self, view) -> None:
        """Dispatch the references of this source's own root: the source the view was opened on."""
        view.dispatch_sync(view.app.coordination_access.reference_context(str(self.loader.root)))

    def command_context(self, view):
        loader = self.loader
        return TargetContext.in_conversation(view.app, loader.root, loader.conversation, loader.me,
                                             loader.project, view.mode,
                                             settings_context=view.command_navigation().settings_context)

    def begin_submission(
        self, view, owner: SubmissionOwner, submission: SubmittedText
    ) -> SubmissionStart:
        """A channel or inbox message queues behind the view's earlier ones; compose stays open."""
        return owner.start_bus(submission, ChannelDestination(self.loader.root, self.loader.conversation, view))

    def schedule_refresh(self, view):
        history = view.message_history
        return history.schedule_source_work(view._refresh_source)

    def painted_read(self, history) -> PaintedRead:
        return ReadWork(history._mark_read(history.source_snapshot()))

    async def change_style(self, history) -> None:
        await self.restyle_to(history, self.loader.style.next())

    def style_differs(self, style) -> bool:
        """Whether the messages are drawn in a style other than ``style``."""
        return type(self.loader.style) is not style

    async def restyle_to(self, history, style) -> None:
        """Draw every message in ``style``, here and in pages read from now on."""
        if not history.can_draw_on_screen or type(style) is type(self.loader.style):
            return
        await history.show_newest(
            RestyledViewportRequest(LatestPosition.hold(history.window), self.loader.restyled(style))
        )

    async def read_revision(self):
        return await self.runtime.run_thread(self.loader.wire_revision)

    async def observe_changes(self, revision):
        return await self.runtime.run_thread(self.loader.observe, revision)

    async def accept_page(
        self, history, edge: DrawnPage, prepared: PreparedTranscriptPage
    ) -> bool:
        if edge.prepared.page.accepts(prepared.page.source):
            return True
        prepared.configure(batch_size=len(prepared.fragments))
        await history.show_newest(
            LatestReplacementViewportRequest(LatestPosition.hold(history.window), self.through),
            arrivals=history._source_state.arriving(prepared, history.drawn_tail_followed),
        )
        return False

    def seen_page(self, history, seen):
        return self.loader.conversation.seen_page(seen)

    async def mark_page(self, page: MessagePage) -> None:
        await self.runtime.run_thread(
            self.loader.core.call, CommsMarkPageReadTool(page=page, worktree=self.loader.project))

    async def compose_access(self) -> ComposeAccess:
        return await self.runtime.run_thread(self.loader.conversation.compose_access, self.loader)

    async def update_mentions(self, view) -> None:
        await self.loader.conversation.update_mentions(view, self.loader)

    async def status_text(self, *, read_only):
        return await self.runtime.run_thread(
            partial(self.loader.conversation.status_text, self.loader, read_only=read_only))

    def accepts(self, loader: WireSource, through) -> bool:
        # Earlier wire cuts stay valid while the bus grows.
        return self.loader is loader
