from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path

from agent_comms.coordination.errors import ReadAgain
from agent_comms.messaging.historical_wire import (
    AllHistoricalSenders,
    HistoricalThread,
    NamedHistoricalSender,
)
from agent_comms.messaging.notification_reads import RecordedNotificationRead
from agent_comms.messaging.page_traversal import HistorySourceKey
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.agent_settings_wire import SettingsScopeContext
from agent_comms.transcript.transcript_wire import RecordedPageSource
from agent_comms.transport.tools.reads import TranscriptPageRead
from agent_comms.ui_model.observation import ReadTranscript
from metaclass_registry.mro_dispatch import handles
from toad.client.connection import Observing
from toad.client.history_state import LiveTranscript
from toad.client.message_file_links import NO_PAGE_FILES
from toad.client.transcript_render import TranscriptPageRenderTask
from toad.messages import QueueEvidenceOwner
from toad.screens.goal_details import OneCellPadding
from toad.screens.modal import DismissibleScreen, ModalPanel
from toad.screens.workspace import WorkspaceFrame
from toad.transcript_preparation import (
    LoadedTranscriptPages,
    SavedTranscript,
)
from toad.widget_view import CenteredView
from toad.widgets.conversation_chrome import Contents
from toad.widgets.history_anchor import HistoryWindow
from toad.widgets.transcript_fragments import TEXTUAL_FRAGMENT_CLASSES
from toad.widgets.transcript_history import LineHistory

from formbridge.key_declarations import TextEntryMode
from textual import on, work
from textual.app import ComposeResult

from textual.events import Mount
from textual.widgets import Select, Static
from textual.worker import WorkerCancelled

from toad.constants import WELCOME
from toad.client.conversation_capabilities import ConversationNavigation
from toad.client.conversation import ConversationKind
from toad.core.input_events import SelectHistoricalIdentity
from toad.core_event_carrier import CoreEventMessage, CoreEventReceiver
from toad.navigation_target import ConversationViewNavigation
from toad.navigation_target import (
    FeedTarget,
    NavigationTarget,
    SelectTarget,
)
from toad.project_path_owner import CheckoutRoot, ProjectPathOwner
from toad.screens.session_view import ManagedSessionScreen, SessionBody, SessionContents
from toad.session_actions import ReturnToViewAction
from toad.client.session_scope import NoSessionOrigin
from toad.thread_identity import SessionIdentity
from toad.widget_actions import WidgetAction
from toad.widgets.comms_chat import CommsChatView
from toad.widgets.session_thread_sidebar import ConversationThreadSidebar
from toad.widgets.side_bar import SideBar, ThreadSidebar
from toad.worker_group import WorkerGroup


class RecordedContents(Contents):
    """The notification subscriber reads the same archive as its history."""

    def __init__(self, source: HistorySourceKey, **kwargs):
        self.notification_operation = partial(RecordedNotificationRead, source=source)
        super().__init__(**kwargs)


class SourceLabel(OneCellPadding, Static):
    """Which saved identity the window shows, and where it came from."""


class HistoricalSessions(
    QueueEvidenceOwner,
    CenteredView,
    CoreEventReceiver,
    ProjectPathOwner,
    WorkspaceFrame,
    DismissibleScreen,
):

    def __init__(
        self,
        observed: Observing,
        threads: tuple[HistoricalThread, ...],
        *,
        name: str | None = None,
        source: str | None = None,
    ):
        super().__init__()
        self.observed = observed
        self.threads = threads
        self.initial_name = name
        self.initial_source = source
        self._selection_generation = 0

    @property
    def coordination_root(self) -> str:
        return str(self.observed.root)

    @property
    def project_root(self) -> Path:
        index = self.query_one(Select).value
        return self.threads[index].thread.worktree.path

    def compose(self) -> ComposeResult:
        with ModalPanel():
            yield SourceLabel(
                "Saved sessions · select an original identity · Esc returns to chats",
            )
            options = [
                (
                    (
                        f"@{item.thread.name} · {item.thread.display_title} · "
                        f"{Path(item.source.original_root).name} · created {item.thread.created_at}"
                    ),
                    index,
                )
                for index, item in enumerate(self.threads)
            ]
            initial = next(
                (
                    index
                    for index, item in enumerate(self.threads)
                    if item.thread.name == self.initial_name
                    and (
                        self.initial_source is None
                        or item.source.key == self.initial_source
                    )
                ),
                0,
            )
            yield Select(options, allow_blank=False, value=initial)
            with HistoryWindow():
                yield Contents()

    @on(Select.Changed)
    @work(exclusive=True, group="historical-selection")
    async def _thread_selected(self, event: Select.Changed) -> None:
        if event.value is Select.BLANK:
            return
        self._selection_generation += 1
        self.workers.cancel_group(self, "historical-handling")
        generation = self._selection_generation
        item = self.threads[event.value]
        previous = self.query_one(Contents)
        content = RecordedContents(item.source.key)
        # This screen's own swap, so this screen withholds its frames: an app-wide batch
        # stops every other screen painting until the remove and the mount both finish.
        with self.hold_frames():
            await previous.remove()
            await self.query_one(HistoryWindow).mount(content)
        self.query_one(SourceLabel).update(
            f"@{item.thread.name} · created {item.thread.created_at}\n"
            f"Source: {item.source.original_root}\n"
            f"Channels/tags: {', '.join(sorted(item.thread.tags)) or 'none'}\n"
            f"Session: {item.thread.session_file or 'No saved session recorded'} · read only"
        )
        access, root = self.app.coordination_access, str(self.observed.root)

        async def load(**kwargs):
            snapshot = await access.transcripts.read(ReadTranscript(root, TranscriptPageRead(
                thread=item.thread.name, page_source=RecordedPageSource(item.source.key), **kwargs)))
            return snapshot.page

        try:
            page = await load()
        except ReadAgain as error:
            if generation == self._selection_generation:
                await content.mount(
                    Static(f"Could not read this saved session: {error}", markup=False)
                )
            return
        if generation != self._selection_generation or not self.is_attached:
            return
        if not page.events and not page.has_older:
            await content.mount(
                Static("No saved messages for this thread.")
            )
        else:
            prepared = await TranscriptPageRenderTask(page, TEXTUAL_FRAGMENT_CLASSES, NO_PAGE_FILES).prepared(self.app.preparation)
            if generation != self._selection_generation or not self.is_attached:
                return
            history = LineHistory(prepared, SavedTranscript(LoadedTranscriptPages(load), page.after, self.app.preparation,
                                                             fragments=TEXTUAL_FRAGMENT_CLASSES),
                                  notification_view=content, source_state=LiveTranscript())
            window = self.query_one(HistoryWindow)
            window.anchor()
            await content.prepare_history(
                history, lambda: generation == self._selection_generation and self.is_attached,
                window=window,
            )
            if generation != self._selection_generation or not self.is_attached:
                return
            async with window.preserve_history():
                await content.mount(history)


    def queue_evidence_changed(self) -> None:
        pass


class CommsContentLoad(WorkerGroup):
    """Loads the conversation content once a route frame is written."""


class ViewAction(WidgetAction, affix="Action"):
    pass


class SavedSessionsAction(ViewAction):
    title = 'Saved sessions'
    keys = {TextEntryMode: ('f8',)}
    priority = True
    show = True

    async def apply(self, context: CommsScreen) -> None:
        observed = context.app.coordination_access.observation.observed()
        threads = await context.app.preparation.run_thread(observed.historical_threads, AllHistoricalSenders())
        if not threads:
            context.notify("No preserved history sources are attached yet.")
            return
        context.app.push_screen(
            context.conversation.historical_sessions(
                partial(HistoricalSessions, observed, threads),
                context.app.coordination_access.observation.observed()
                .sidebar.observation.thread_names(),
            )
        )


class MessageStyleAction(ViewAction):
    title = 'IRC / Markdown'
    keys = {TextEntryMode: ('ctrl+t',)}
    show = True

    def apply(self, context: CommsScreen) -> None:
        if chat := context.query_one_optional(CommsChatView):
            history = chat.message_history
            history.run_worker(history.toggle_style, group="message-style")


class FocusPromptAction(ViewAction):
    # toad.widgets.conversation.FocusPromptAction is saved as FocusPromptAction.
    saved_key = "CommsFocusPromptAction"

    def apply(self, context: CommsScreen) -> None:
        if chat := context.query_one_optional(CommsChatView):
            chat.prepare_prompt()


class CommsScreen(
    ConversationViewNavigation,
    ConversationNavigation,
    CheckoutRoot,
    ManagedSessionScreen[ThreadSidebar],
    can_focus=False,
    actions=(ViewAction, ReturnToViewAction),
):
    """A channel or DM represented as a native concurrent Toad session."""

    AUTO_FOCUS = "CommsChatView Prompt TextArea"
    def __init__(
        self,
        *,
        project_path: Checkout,
        identity: SessionIdentity,
        conversation: ConversationKind,
        wire_root: str,
        settings_context: SettingsScopeContext = SettingsScopeContext.global_only(),
    ) -> None:
        self.settings_parent_context = settings_context
        super().__init__()
        self.project_path = project_path
        self._identity = identity
        self.conversation: ConversationKind = conversation
        self.wire_root = wire_root
        self._content_ready = asyncio.Event()
        self._content_error: BaseException | None = None
        self._content_loaded = False


    @property
    def coordination_root(self) -> str | None:
        return self.wire_root

    @property
    def origin(self) -> NoSessionOrigin:
        """A conversation tab belongs to no session, so it has no session transcript."""
        return NoSessionOrigin(self.id or "conversation tab")

    def make_thread_sidebar(self):
        return ConversationThreadSidebar(self)

    def compose(self) -> ComposeResult:
        content = (
            (self.create_chat(),)
            if self._content_loaded
            else (
                Static(f"Opening {self.conversation.initial_label}…"),
            )
        )
        yield SessionBody(
            self.thread_sidebar,
            SessionContents(*content),
        )

    def create_chat(self) -> CommsChatView:
        """One route-bound conversation factory for compose and lazy hydration."""
        return CommsChatView(
            self.project_path,
            me=self.thread_identity.thread_name(),
            conversation=self.conversation,
            wire_root=self.wire_root,
        )

    @handles(SelectHistoricalIdentity)
    async def select_historical_identity(self, event: SelectHistoricalIdentity, message: CoreEventMessage) -> None:
        message.stop()
        observed = self.app.coordination_access.observation.observed()
        threads = await self.app.preparation.run_thread(
            observed.historical_threads, NamedHistoricalSender(event.name)
        )
        if not threads:
            self.notify("This sender has no preserved identity declaration.")
            return
        self.app.push_screen(
            HistoricalSessions(
                observed, threads, name=event.name, source=event.source
            )
        )


    @on(Mount)
    def on_mount(self) -> None:
        if not self._content_loaded:
            self.screen.frame_presentation.defer(self, self._start_hydration)
            return
        self._prepare_content()

    def _start_hydration(self) -> None:
        """Only a written route frame may start conversation composition."""
        if not self._content_loaded:
            CommsContentLoad.run_on(self, self._load_content)

    def _prepare_content(self) -> None:
        self.observe_core(self.app.events)
        chat = self.query_one(CommsChatView)
        chat._me = self.thread_identity.thread_name()
        chat.project_path = self.project_path
        # Shared navigation may already belong to another tab when hydration
        # finishes. Its actor/target are bound by the mode transition owner.
        chat.prepare_prompt()

    async def _load_content(self) -> None:
        if self._content_loaded or not self.is_attached:
            return
        self._content_loaded = True
        try:
            # The navigation/sidebar shell is already visible in its chosen
            # state. Hydrate only the conversation; retain those exact controls
            # and their scroll position throughout the opening transition.
            content = self.query_one(SessionContents)
            await content.remove_children()
            await content.mount(self.create_chat())
            if self.is_attached:
                self._prepare_content()
                if self.is_current:
                    await self.screen.prepare_navigation()
                    await self.screen.layout_navigation()
        except BaseException as error:
            self._content_error = error
            raise
        finally:
            self._content_ready.set()

    async def wait_content_ready(self) -> None:
        await self._content_ready.wait()
        if self._content_error is not None:
            raise self._content_error

    async def close_presentation(self) -> None:
        """Join hydration before its controls or input pump are pruned."""
        for worker in CommsContentLoad.cancel_all(self):
            try:
                await worker.wait()
            except WorkerCancelled as error:
                self._content_error = error
        self._content_ready.set()

    def after_activation_callback(self):
        if chat := self.query_one_optional(CommsChatView):
            chat.attach_pooled_composer()
            return chat.prepare_prompt
        return None



    def focus_sidebar_return(self) -> None:
        if (chat := self.query_one_optional(CommsChatView)) and (prompt := chat.active_composer):
            target = prompt.prompt_text_area
            if target.focusable:
                self.screen.set_focus(target, scroll_visible=False)

    @on(SideBar.Dismiss)
    def on_side_bar_dismiss(self, event: SideBar.Dismiss) -> None:
        event.stop()
        FocusPromptAction().apply(self)


    async def open_sidebar_target(self, target: NavigationTarget) -> None:
        """Navigation from a conversation tab is home's: home is prepared as the origin first."""
        home = await self.app.prepare_session(WELCOME)
        await home.origin.require().prepare_history_origin()
        await super().open_sidebar_target(target)

    @handles(SelectTarget)
    async def on_select_target(self, event: SelectTarget) -> None:
        await self.open_sidebar_target(event.target)


    async def show_feed(self) -> None:
        await self.open_sidebar_target(FeedTarget())

    async def return_to_view(self) -> None:
        await ReturnToViewAction().apply(self)

    async def show_direct_messages(self) -> None:
        await self.return_to_view()
        self.app.session_navigation.direct_messages()

    async def toggle_irc(self) -> None:
        await self.conversation.toggle_irc(self)

    async def open_direct_messages(self) -> None:
        await self.conversation.toggle_dm(self)
