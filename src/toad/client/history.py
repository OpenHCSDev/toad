"""A channel or direct conversation's history as every frontend reads it: which painted messages
wait to be marked read, and the acknowledgement that marks them."""
from collections.abc import Callable
from functools import partial
from abc import abstractmethod
from pathlib import Path

from agent_comms.coordination.errors import ReadAgain
from agent_comms.messaging.historical_wire import (
    ConversationObservation,
    ConversationRevision,
    UnobservedConversation,
)
from agent_comms.messaging.message_page import MessagePage
from agent_comms.messaging.message_reference import MessageReference

from agent_comms.messaging.revision_views import RegistrationsView
from agent_comms.presentation import WireRevision
from agent_comms.presentation import NoRevision, ReadState
from metaclass_registry.mro_dispatch import handles
from objectstate.object_state import FieldProxy

from toad.client.composer_pool import ComposerPoolHost
from toad.client.conversation import ConversationKind
from toad.client.fragment_parts import FragmentKey
from toad.client.wire_pages import (
    PreparedWirePage,
    WirePage,
    WirePageBuffer,
    WireSource,
)
from toad.core.link_context_changed import Publication
from toad.core.source_events import TranscriptSourceWorkFinished
from toad.client.conversation_capabilities import ConversationActivity

from toad.client.fragments import EvidencedFragment, HistoryFragment
from toad.client.history_preparation import HistorySourceSnapshot
from toad.client.history_reads import NothingToRead, PaintedRead, ReadMarking
from toad.client.history_state import (
    DEFERRED_WORK,
    TRANSIENT_SOURCE_ERRORS,
    SourceWork,
)
from toad.client.prepared_pages import ReplaceablePageSource
from toad.client.source_resumption import ResumesSource


class ReadMarkedHistory(ReadMarking, ResumesSource):
    """A history whose painted messages are acknowledged: the one map of painted evidence
    waiting for Core, and the acknowledgement that retires it. A mixin beside the native
    history, so its hooks are declared without ABC's metaclass."""

    page_source: ReplaceablePageSource
    view: WireView

    def __init__(self, *args, **kwargs) -> None:
        self._painted_reads: dict[FragmentKey, EvidencedFragment] = {}
        self._last_sent_references: tuple[MessageReference, ...] = ()
        self._read_mark_scheduled: bool = False
        self._followed_style: type | None = None
        """The message-style setting last drawn (`follow_message_style`); none until the first
        follow or the conversation's source is bound (`initialize_source` sets the source's)."""
        super().__init__(*args, **kwargs)

    @property
    def last_sent_references(self) -> tuple[MessageReference, ...]:
        """The most recent outgoing message's references, updated incrementally when
        pages commit — never a reverse scan of all fragments."""
        return self._last_sent_references

    def note_sent_references(self, fragments: tuple) -> None:
        """Check the given (new) fragments for the most recent sent references.
        Called by the page commit path with only the arriving fragments."""
        for fragment in reversed(fragments):
            if references := fragment.sent_references:
                self._last_sent_references = references
                return

    # Reading the bound source's first page; a frontend may show it.
    reading = False

    @classmethod
    def empty_page(cls):
        return PreparedWirePage.empty(WirePage.unread())

    def initialize_source(self, source: WireSource) -> None:
        """Bind the conversation to read; the first refresh draws its newest page."""
        self._painted_reads.clear()
        self.page_source.close()
        self.page_source = WirePageBuffer(source, self.page_source.through, self.app.preparation,
                                          revision=UnobservedConversation(),
                                          fragments=source.fragments)
        self._followed_style = type(self.page_source.loader.style)

    @property
    def undrawn(self) -> bool:
        """Nothing of the bound source has been drawn yet."""
        return all(view.prepared.page.after.requires_read() for view in self.pages)

    @property
    def source_identity(self):
        # Growth of the bus is not another source: reads ahead stay valid.
        return self.page_source.scope, self.selected_categories

    async def source_is_current(self, snapshot: HistorySourceSnapshot) -> bool:
        """Whether the route still selects this source's bus and nothing replaced the history."""
        source = self.page_source
        if not snapshot.current(self):
            return False
        return (await source.route_is_current()
                and source is self.page_source and snapshot.current(self))

    async def read_changes(self) -> bool:
        """Draw what changed in the source; False when the stores are as last drawn."""
        source = self.page_source
        self.reading = self.undrawn
        try:
            observed = await source.observe_changes(source.revision)
            if source is not self.page_source:
                return False
            return await observed.apply(self, source)
        finally:
            self.reading = False

    def prepare_viewport(self) -> None:
        super().prepare_viewport()
        if self.can_draw_on_screen and not self.window.scroll_in_motion:
            self.mark_visible()
            self.follow_message_style()

    @property
    def configured_message_style(self):
        """Wire and thread histories follow the settings of their own view."""
        return self.view.settings.ui.message_style

    def follow_message_style(self) -> None:
        """Draw the messages in the style the view's settings now name (its override, else
        the app's) when that setting changes, once the history can draw: a change made while
        it could not is drawn when it next lays out. The setting only says how a tab first
        lays out and what a settings change switches to; the toggle switches the open tab
        (`ConversationUiSettings.message_style`), so a layout after a toggle compares the
        setting with the one last followed, never with the drawn style, or it would undo
        the toggle."""
        style = self.configured_message_style
        if self.can_draw_on_screen and style is not self._followed_style:
            self._followed_style = style
            if self.page_source.style_differs(style):
                self.schedule_source_work(partial(self.restyle, style()))

    def source_resumed(self) -> None:
        super().source_resumed()
        self.mark_visible()

    async def toggle_style(self) -> None:
        """Draw every message in the other style, here and in pages read from now on."""
        await self.page_source.change_style(self)

    async def restyle(self, style) -> None:
        """Draw every message in ``style`` (the message-style setting changed)."""
        await self.page_source.restyle_to(self, style)

    def mark_visible_after_paint(self) -> None:
        """Try marking read again once the frontend has painted its next frame, coalesced so
        painting many rows in one scroll frame schedules one callback instead of N. Defers
        while the window is actively scrolling; settle flushes `prepare_viewport()` once."""
        if self.window.scroll_in_motion:
            return
        if not self._read_mark_scheduled:
            self._read_mark_scheduled = True
            self.call_after_refresh(self._run_scheduled_mark_visible)

    def _run_scheduled_mark_visible(self) -> None:
        self._read_mark_scheduled = False
        self.mark_visible()

    @abstractmethod
    def withdraw_view(self) -> None:
        """The route no longer reads this conversation: stop showing it."""

    async def refresh_source(self) -> None:
        """Read the conversation again, as the view reads it now."""
        await self.view._refresh()

    def retain_painted(self, fragment: HistoryFragment) -> None:
        """Keep actual painted evidence until its original page is acknowledged."""
        fragment.retain_painted(self)

    def retire_painted(self, fragments: tuple[EvidencedFragment, ...], proof: MessagePage) -> None:
        """Release only these receipts, never a newer paint of the same message."""
        for fragment in fragments:
            if fragment.evidence is proof:
                fragment.evidence = None
                if self._painted_reads.get(fragment.key) is fragment:
                    del self._painted_reads[fragment.key]

    def read_fragments(self) -> tuple[EvidencedFragment, ...]:
        if not self.is_attached or not self.can_draw_on_screen:
            return ()
        return tuple(self._painted_reads.values())

    def read_visible(self) -> PaintedRead:
        if not self.is_attached or self.window.scroll_in_motion:
            return NothingToRead()
        if not self.read_fragments():
            return NothingToRead()
        return self.page_source.painted_read(self)

    async def _mark_read(self, snapshot: HistorySourceSnapshot) -> None:
        if not await self.source_is_current(snapshot):
            if snapshot.current(self):
                if self.page_source.route_replaced():
                    self.withdraw_view()
            elif self.is_attached:
                self.mark_visible_after_paint()
            return
        if (selected := self.page_source.seen_page(self, self.read_fragments())) is not None:
            await self._mark_page(*selected, snapshot)

    async def _mark_page(
        self, page: MessagePage, marked: tuple[EvidencedFragment, ...], snapshot: HistorySourceSnapshot
    ) -> None:
        source = self.page_source
        proof = marked[0].evidence
        try:
            await source.mark_page(page)
            self.retire_painted(marked, proof)
        except ReadAgain:
            # Every queued fragment carrying that same refused proof must
            # release it before reloading can paint a replacement. Keep
            # unrelated proofs and any newer paint already queued meanwhile.
            refused = tuple(fragment for fragment in self._painted_reads.values()
                            if fragment.evidence is proof)
            self.retire_painted((*marked, *refused), proof)
            # The viewer, peer, channel scope or bus changed after the page
            # was read: draw the conversation as it is read now.
            if snapshot.current(self):
                await self.reload_notification_source()
        finally:
            if self.is_attached:
                self.mark_visible_after_paint()

    async def reload_notification_source(self) -> None:
        """Forget what was observed, so the next refresh reads the page and its cut afresh."""
        self.page_source.revision = UnobservedConversation()
        await self.refresh_source()


class WireView(ConversationActivity, ComposerPoolHost):
    """A frontend's view of one wire conversation, as its page source, its sends and its
    commands address it. A plain parent: each toolkit's widget metaclass would conflict
    with ABCMeta.

    Listed before the frontend's conversation class: a conversation answers these for a
    thread's transcript and its sources, and a wire view's page source answers them
    instead."""

    conversation: ConversationKind
    message_history: ReadMarkedHistory
    settings: FieldProxy

    @property
    def composer_placeholder(self) -> str:
        return self.conversation.initial_placeholder

    def show_mention_candidates(self, mentions) -> None:
        self.on_composer("mentions", lambda composer: composer.set_mention_candidates(mentions))

    def begin_submission(self, owner, submission):
        """A channel or inbox message goes where this view's page source says."""
        return self.message_history.page_source.begin_submission(self, owner, submission)

    async def command_target_context(self):
        """Commands address the conversation this view's page source reads."""
        return self.message_history.page_source.command_context(self)

    def status_thread(self):
        """Peer status does not grant access to the peer's transcript: the page source opens it."""
        return self.message_history.page_source.status_thread(self.app.coordination_access)

    def history_loading(self) -> bool:
        """The wire history is reading its first page."""
        return self.message_history.reading

    @property
    @abstractmethod
    def mode(self) -> str:
        """The session this view belongs to, as commands target it."""

    def apply_message_style(self) -> None:
        """The message-style setting changed for this tab (its override or the app's): draw
        the bus messages in the style it now resolves to (the `message_style` effect)."""
        self.message_history.follow_message_style()

    def shows(self, root: str | Path, conversation: ConversationKind) -> bool:
        """Whether this view is still open on this conversation, read from this root."""
        return (self.wire_view_open() and conversation == self.conversation
                and self.message_history.page_source.reads_from(root))

    @abstractmethod
    def wire_view_open(self) -> bool:
        """Whether this view is still open in its frontend."""

    async def show_sent(self, sent: MessageReference) -> None:
        """A message this view sent was accepted: follow the conversation's end and read it
        now; the queue entry retires once `sent` is drawn. (Each frontend's view wrote these
        two steps itself, on the same window under two names.)"""
        self.window.jump_to_latest()
        await self._refresh()

    async def _refresh(self) -> SourceWork:
        """Ask the page source for a read of what changed, as this view's source work. A view
        that is no longer attached has nothing to draw into: its read is deferred. (Textual's
        view said so; Qt's scheduled the read for a view already torn down.)"""
        if not self.is_attached:
            return DEFERRED_WORK
        return self.message_history.page_source.schedule_refresh(self)

    _refreshed_from: ReadState | None = None
    """The observer's announcement the last refresh began from; none before the first."""
    _config_revision: ReadState = NoRevision()
    """The announcement the thread's config (compose, label, status, mentions) was last read at."""

    @staticmethod
    def _conversation_stores_changed(seen: ConversationObservation, announced: ReadState) -> bool:
        """Whether ``announced`` moved any store that can change this wire conversation's
        messages, sequence, or display selection (bus, history, registry, catalog).
        Pure activity, read-marker, notification, goal, or expiry ticks need zero RPCs."""
        if isinstance(seen, ConversationRevision) and isinstance(announced, WireRevision):
            before = seen.stores
            return (
                not before.selection_reusable_from(announced)
                or before.bus_seq != announced.bus_seq
                or before.bus_changes != announced.bus_changes
            )
        return not seen.matches_stores(announced)

    def needs_wire_refresh(self, announced: ReadState) -> bool:
        """Whether ``announced`` moved any store affecting this wire conversation's
        messages, display selection, or thread config (bus, history, registry, catalog)."""
        history = self.message_history
        return (
            history.undrawn
            or self._conversation_stores_changed(history.page_source.revision, announced)
            or announced.changed_since(RegistrationsView(), self._config_revision)
        )

    async def _refresh_source(self) -> None:
        """Read what changed in the conversation and draw it: the history's source work.
        The thread's config is read on the first refresh and when registrations/catalog moved
        (RegistrationsView), not on every activity heartbeat or bus message."""
        history = self.message_history
        announced = self.app.coordination_access.revision
        try:
            await history.read_changes()
        finally:
            self.source_read()
        self._refreshed_from = announced
        self.submissions.settle()
        self.source_drawn()
        if announced.changed_since(RegistrationsView(), self._config_revision):
            self._config_revision = announced
            self.read_thread_config()

    def source_read(self) -> None:
        """A read of the conversation ended, drawn or not: a frontend that holds something
        until the first one (Qt's `wait_content_ready`) releases it here."""

    def source_drawn(self) -> None:
        """What changed is drawn: a frontend draws what it shows beside the history from the
        same read (Qt's receipt, thread status and working mark; Textual's follow the
        references and the turn as they change)."""

    @abstractmethod
    def read_thread_config(self) -> None:
        """Start `_refresh_thread_config` on this frontend's loop; a read already running is
        replaced or followed, as the loop does."""

    async def _refresh_thread_config(self) -> None:
        """Read the thread's compose access, mentions and status: facts that change when its
        config changes (ThreadsObserved), not on every bus message. Every step is fenced: a
        view whose source was replaced meanwhile, or a read Core asks to repeat, shows nothing
        of it. (Each frontend's view wrote this sequence; Qt's had neither fence and read the
        page source's three answers by hand.)"""
        history = self.message_history
        source = history.page_source
        snapshot = history.source_snapshot()
        try:
            if not await history.source_is_current(snapshot):
                return
            await self.thread_label_read()
            compose = await source.compose_access()
            if not await history.source_is_current(snapshot):
                return
            await self.refresh_composer(compose)
            await source.update_mentions(self)
            if not await history.source_is_current(snapshot):
                return
            self.mentions_read()
            status = await source.status_text(read_only=compose.read_only)
        except (*TRANSIENT_SOURCE_ERRORS, ReadAgain):
            return
        if not await history.source_is_current(snapshot):
            return
        self.thread_status = status
        self.thread_status_shown()

    async def thread_label_read(self) -> None:
        """The conversation's own label, where a frontend draws it from this read (Qt's
        composer label); Textual draws its label as the page source's identity changes."""

    def mentions_read(self) -> None:
        """The mention roster is current: a frontend marks what it shows (Textual's history
        is marked visible once the roster is drawn)."""

    def thread_status_shown(self) -> None:
        """The status line changed: a frontend that follows the end keeps it in view."""

    def thread_presented(self, presentation) -> None:
        super().thread_presented(presentation)
        self.read_thread_config()

    def _reconcilable_source(self, source, snapshot, access) -> bool:
        history = self.message_history
        return (
            source is history.page_source
            and snapshot.current(history)
            and source.uses_observation(access.observation.observed())
        )

    @handles(TranscriptSourceWorkFinished)
    async def reconcile_finished_source_work(self, event: TranscriptSourceWorkFinished, message: Publication) -> None:
        """Reconcile an observation which arrived during this history's source work.
        (Textual's channel view did; Qt's history published the event to nobody.)"""
        history = self.message_history
        if message.publisher is not history:
            return
        source = history.page_source
        access = self.app.coordination_access
        self.submissions.settle()
        if (not history.state.accepts_source_work
                or not source.uses_observation(access.observation.observed())):
            return
        if self._refreshed_from != access.revision:
            # The observer announced a change while this work ran. The history
            # may have read it from the stores already; mention completion
            # reads the observer's snapshot, which only now shows it.
            await self._refresh()
            return
        if not self._conversation_stores_changed(source.revision, access.revision):
            return
        snapshot = history.source_snapshot()
        if not snapshot.current(history):
            return
        # A read can also be newer than the observer's last announcement. Their
        # file revisions are identities, not an ordering: ask the service
        # itself before reading again, rather than rereading an already
        # current page until the observer's next tick.
        revision = await source.read_revision()
        if (self._reconcilable_source(source, snapshot, access)
                and self._conversation_stores_changed(source.revision, revision)):
            await self._refresh()

    dispatch_sync: Callable[[object], None]
    """Hand the view the references its label and commands are read from: its
    conversation's dispatch answers."""
