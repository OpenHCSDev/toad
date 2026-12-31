from __future__ import annotations

import asyncio
from abc import abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import ClassVar

from agent_comms.coordination.errors import DMScopeChanged, Refused
from agent_comms.execution.acp_extension import CoordinationChangedUpdate
from agent_comms.execution.transcript_sources import TranscriptCursor
from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.nominal.field_codec import AcpSessionId
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.agent_settings_wire import SettingsScopeContext
from metaclass_registry.declared_family import DeclaredFamily
from metaclass_registry.mro_dispatch import handles
from textual.css.native import Keyword, NativeDeclaration, Variable
from textual.css.styles import Styles
from textual.geometry import Size
from textual.style import Style
from textual.widgets.option_list import Option
from toad.client.session_scope import ThreadViewNavigation
from toad.frame_presentation import AnimatedContent
from toad.mcp_commands import MCPDecision, MCPSelection
from toad.mcp_declarations import Declaration, Inventory
from toad.mcp_inventory import UNAVAILABLE_INVENTORY_TEXT, read_inventory
from toad.native_style import AutoHorizontal, AutoLineLabel, CenteredText
from toad.screens.mcp_decision import MCPDecisionScreen
from toad.screens.modal import CenteredDismissibleScreen, SurfacePanel
from toad.widgets.acting_button import ActingButton, DismissButton
from ui_theme.effects import Band, Wipe
from ui_theme.scheme import AccentColour, PrimaryColour

from formbridge.key_declarations import TextEntryMode
from textual import containers, getters, on
from textual.app import ComposeResult
from textual.command import DiscoveryHit, Hit, Hits, Provider, SimpleCommand
from textual.content import Content
from textual.document._editing import EditingMode
from textual.events import Mount
from textual.reactive import Required, var
from textual.widget import Widget
from textual.widgets import (
    DirectoryTree,
    OptionList,
    Static,
    Tree,
)

from toad.client.session_disposition import SessionDisposition
from toad.agent_binding import AgentConnection
from toad.command_target_scope import CommandTargetScope
from toad.core import events as core_events
from toad.no_worker import UnitFuture
from toad.session_titles import NamedBoundSources
from toad.core import input_events
from toad.core.events import SessionChangedEvent
from toad.format_path import format_path
from toad.launch_binding import AgentBinding, NoAgent
from toad.navigation_target import (
    FeedTarget,
    SelectTarget,
)
from toad.project_path_owner import CheckoutRoot
from toad.screens.session_view import ManagedSessionScreen, SessionBody, SessionContents
from toad.session_presentation import (
    MailboxSessionSources,
    OperationalSessionPresentation,
    OperationalSessionSources,
)
from toad.client.session_tracker import SessionDetails
from toad.thread_identity import NoThreadIdentity, ThreadIdentity
from toad.widget_actions import (
    DeclaredWidgetActions,
    HiddenActions,
    NativeMethodKeys,
    SessionNavigationAction,
    WidgetAction,
)
from toad.widgets.conversation import Conversation, SourcesScope
from toad.client.history_reads import NothingToRead, PaintedRead, ReadWork
from toad.widgets.project_directory_tree import ProjectDirectoryTree
from toad.widgets.project_panel import NO_PROJECT_VIEW, ProjectSearchButton, ProjectView
from toad.widgets.session_thread_sidebar import SessionThreadSidebar
from toad.widgets.side_bar import SideBar
from toad.widgets.splash_text import ThreadLoading


class MCPDecisionButton(ActingButton):
    """Opens its decision for the selected server."""

    def __init__(self, command: MCPDecision) -> None:
        super().__init__(command.label, disabled=True)
        self.command = command

    async def act(self) -> None:
        self.query_ancestor(MCPInventoryScreen).open_decision(self.command)


class RefreshInventory(ActingButton):
    """Reads the MCP inventory again."""

    async def act(self) -> None:
        self.query_ancestor(MCPInventoryScreen).refresh_inventory()


class InventoryPanel(SurfacePanel):
    native_theme = (NativeDeclaration.of(Styles.border, Keyword("round"), Variable(AccentColour.name)),)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = self.styles.height = "85%"
        self.styles.padding = (1, 2)


class InventoryStatus(Static):
    """The package's rendered inventory, or why it is unavailable."""


class InventoryRows(OptionList):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.height = 8


class InventoryButtons(AutoHorizontal):
    """Its look is its bases."""


class MCPInventoryScreen(CenteredDismissibleScreen[None]):
    """The Pi package owns the inventory; this screen never owns decisions."""

    def __init__(self, project_root: Path) -> None:
        super().__init__()
        self.project_root = project_root
        self._inventory: Inventory | None = None
        self._selected: Declaration | None = None

    def compose(self) -> ComposeResult:
        with InventoryPanel():
            with containers.VerticalScroll():
                yield InventoryStatus(
                    "Loading read-only Pi MCP package inventory…",
                    markup=False,
                )
            yield InventoryRows()
            with InventoryButtons():
                for member in MCPDecision.members_with(MCPDecision):
                    yield MCPDecisionButton(member())
            with InventoryButtons():
                yield RefreshInventory("Refresh")
                yield DismissButton("Close")

    @on(Mount)
    def on_mount(self) -> None:
        self.refresh_inventory()

    def refresh_inventory(self) -> None:
        self._inventory = None
        self._selected = None
        self.query_one(InventoryRows).clear_options()
        self._update_actions()
        self.query_one(InventoryStatus).update(
            "Loading read-only Pi MCP package inventory…"
        )
        # Exclusive: a newer read cancels the older one; unmount cancels the screen's workers.
        self.run_worker(self._fetch(), group="inventory", exclusive=True)

    async def _fetch(self) -> None:
        # read_inventory owns the unavailable state (None) for its typed failures.
        inventory = await read_inventory(self.project_root)
        if self.is_attached:
            self._inventory = inventory
            self.query_one(InventoryStatus).update(
                UNAVAILABLE_INVENTORY_TEXT if inventory is None else inventory.render()
            )
            if inventory is not None:
                options = [
                    Option(
                        f"{row.scope.declared_name} / {row.id} · {row.status.declared_name}",
                        id=row.option_id,
                    )
                    for row in inventory.rows
                ]
                self.query_one(InventoryRows).add_options(options)

    def _selection(self) -> MCPSelection | None:
        if self._inventory is None or self._selected is None:
            return None
        return MCPSelection(self._inventory, self._selected)

    def _update_actions(self) -> None:
        selection = self._selection()
        for button in self.query(MCPDecisionButton):
            button.disabled = selection is None or not button.command.available(selection)

    @on(OptionList.OptionHighlighted)
    def on_row_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        snapshot = self._inventory
        self._selected = (
            next(
                (
                    row
                    for row in snapshot.rows
                    if row.option_id == event.option_id
                ),
                None,
            )
            if snapshot is not None
            else None
        )
        self._update_actions()

    def open_decision(self, command: MCPDecision) -> None:

        selection = self._selection()
        if selection is None:
            return
        self.app.push_screen(
            MCPDecisionScreen(selection, command),
            lambda _: self.refresh_inventory(),
        )


class FutureText(CenteredText, AutoLineLabel, AnimatedContent[Band], Static):
    """Reveal one text from elapsed time, then leave it still."""

    native_theme = (NativeDeclaration.of(Styles.color, Variable(PrimaryColour.name)),)
    ALLOW_SELECT = False
    BARS: ClassVar[list[str]] = ["▉", "▊", "▋", "▌", "▍", "▎", "▏", " "]

    def __init__(self, text: Content, *, speed: float = 16.0):
        self.text = text
        length = len(text) + 1
        self.effect = Wipe(AccentColour, width=1 / length,
                           duration=(length + 1) / speed)
        super().__init__()

    @on(Mount)
    def on_mount(self) -> None:
        self.run_effect(self.effect)

    def get_content_width(self, container: Size, viewport: Size) -> int:
        return self.text.cell_length

    def render(self) -> Content:
        frame = self.effect_frame(self.effect)
        if frame.start == frame.end:
            return self.text
        progress, fraction = divmod(frame.end * (len(self.text) + 1), 1)
        text = self.text[:int(progress)]
        if progress < 1:
            return text
        cursor = self.BARS[7 - int(fraction * 8)]
        style = Style(foreground=self.app.colours.colour(frame.colour))
        return Content.assemble(text, (cursor, style + Style(reverse=True)),
                                (cursor, style), " " * (len(self.text) + 1 - len(text)))


class SessionCommands(Provider, DeclaredFamily, affix="Provider"):
    @property
    def session(self) -> MainScreen:
        screen = self.screen.app.selected_session
        assert isinstance(screen, MainScreen)
        return screen

    @abstractmethod
    def commands(self, session: MainScreen) -> Iterable[SimpleCommand]: ...

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for name, callback, help_text in self.commands(self.session):
            if (score := matcher.match(name)) > 0:
                yield Hit(score, matcher.highlight(name), callback, help=help_text)

    async def discover(self) -> Hits:
        for name, callback, help_text in self.commands(self.session):
            yield DiscoveryHit(name, callback, help=help_text)


class ModeProvider(SessionCommands):
    def commands(self, session: MainScreen) -> Iterable[SimpleCommand]:
        for mode in sorted(
            session.conversation.agent_binding.available_modes,
            key=lambda mode: mode.name,
        ):
            yield SimpleCommand(
                mode.name,
                partial(session.conversation.set_mode, mode.value),
                mode.description,
            )


class MCPInventoryProvider(SessionCommands):
    def commands(self, session: MainScreen) -> Iterable[SimpleCommand]:
        yield SimpleCommand(
            "Pi MCP inventory",
            session.open_mcp_inventory,
            "Read-only package snapshot",
        )


class SessionOpening(Static):
    """The line shown while the session's content opens, or why it could not."""


class ScreenContent(DeclaredFamily, affix="Content"):
    """Content state owns its label, preparation slot and completion."""

    def line(self) -> str:
        """The opening line this content state shows; empty hides it."""
        return ""

    def render(self, screen: MainScreen) -> Static:
        """Describe content preparation; connection state belongs to its status row."""
        line = self.line()
        return self.label(screen, line, visible=bool(line))

    async def wait(self, screen: MainScreen) -> None:
        """States without pending opening work have no waiters to hold."""

    async def prepare(self, screen: MainScreen) -> None:
        """States that do not mount content again do nothing on prepare."""

    def finish(self, screen: MainScreen, content: ScreenContent) -> None:
        if screen.content is not self:
            return
        screen.content = content
        content.render(screen)
        self.finished()

    def finished(self) -> None:
        """Only opening content has completion waiters to release."""

    def close(self, screen: MainScreen) -> None:
        self.finish(screen, ClosedContent())

    def detaching(self, screen: MainScreen) -> None:
        """Only mounted content has reader keys to withdraw."""

    def keyboard_scopes(self, screen: MainScreen) -> tuple[DeclaredWidgetActions, ...]:
        return (screen,)

    def read_visible(self, screen: MainScreen) -> PaintedRead:
        return NothingToRead()

    def focus_prompt(self, screen: MainScreen, *, scroll_end: bool = True) -> None:
        """Content without a mounted composer has no focus target."""

    def focus_sidebar_return(self, screen: MainScreen) -> None:
        """Content without a mounted composer has no return target."""

    async def attached(self, screen: MainScreen) -> None:
        """Repaint the current content state when its session becomes ready."""
        self.render(screen)

    def label(self, screen: MainScreen, text: str, *, visible: bool) -> Static:
        label = screen.query_one_optional(SessionOpening)
        if label is None:
            label = SessionOpening(markup=False)
        label.update(text)
        label.display = visible
        return label


class PreparableContent(ScreenContent, declared_name=None):
    """A content state that prepares the screen's conversation when selected."""

    async def prepare(self, screen: MainScreen) -> None:
        await screen._prepare_content()


@dataclass(eq=False)
class OpeningContent(PreparableContent):
    completion: UnitFuture = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )

    def line(self) -> str:
        return ThreadLoading.LABEL

    async def wait(self, screen: MainScreen) -> None:
        await asyncio.shield(self.completion)
        await screen.content.wait(screen)

    def finished(self) -> None:
        self.completion.set_result(None)

    def detaching(self, screen: MainScreen) -> None:
        replacement = OpeningContent(self.completion)
        screen.content = replacement
        replacement.render(screen)


class ClosedContent(ScreenContent):
    def finish(self, screen: MainScreen, content: ScreenContent) -> None:
        """In-flight preparation cannot revive a closed tab."""


class NavigatedOpeningContent(OpeningContent):
    async def prepare(self, screen: MainScreen) -> None:
        """Navigation runs _prepare_content after mounting; selecting the shell does no I/O."""


class ReadyContent(PreparableContent):
    def keyboard_scopes(self, screen: MainScreen) -> tuple[DeclaredWidgetActions, ...]:
        return (screen, *screen.conversation.keyboard_scopes())

    def detaching(self, screen: MainScreen) -> None:
        self.finish(screen, OpeningContent())

    def focus_prompt(self, screen: MainScreen, *, scroll_end: bool = True) -> None:
        screen.conversation.focus_prompt(scroll_end=scroll_end)

    def focus_sidebar_return(self, screen: MainScreen) -> None:
        target = screen.conversation.prompt.prompt_text_area
        if target.focusable:
            screen.screen.set_focus(target, scroll_visible=False)

    def read_visible(self, screen: MainScreen) -> PaintedRead:
        return screen.conversation.painted_read(partial(self.read_work, screen))

    def read_work(self, screen: MainScreen, through: TranscriptCursor) -> ReadWork:
        """Only a painted cursor reaches route selection and the write worker."""
        conversation = screen.conversation
        app = screen.app
        access = app.coordination_access
        identity = screen.thread_identity
        project = screen.project_path
        source_root = identity.read_root(access)

        def acknowledge(cursor) -> None:
            access.observing(source_root).mark_thread_read(identity, project, cursor)

        async def mark():
            try:
                await conversation.transcript.mark_read(
                    through,
                    acknowledge,
                    lambda: app.selected_session is screen,
                )
            except DMScopeChanged as error:
                app.show_error(error, "DM read not marked")

        return ReadWork(mark())


class FailedContent(ScreenContent):
    def __init__(self, error: BaseException) -> None:
        self.error = error

    def line(self) -> str:
        return f"Thread unavailable: {self.error}"

    async def wait(self, screen: MainScreen) -> None:
        raise self.error

    async def prepare(self, screen: MainScreen) -> None:
        agent = screen.presentation.operational_binding
        if agent.ready:
            await self.attached(screen)
        else:
            self.render(screen)

    async def attached(self, screen: MainScreen) -> None:
        self.finish(screen, OpeningContent())
        if screen.is_current:
            await screen.prepare_presentation()


class MainAction(WidgetAction, affix="Action"):
    """What an agent session's screen does on its own keys."""


class GoHomeAction(MainAction):
    """Open the Comms home: the workspace's welcome view."""

    title = "Home"
    keys = {TextEntryMode: ("ctrl+h",)}

    async def apply(self, context: MainScreen) -> None:
        await context.app.select_session(context.app.tab_order.home)


class MainScreen(ThreadViewNavigation, NamedBoundSources, CommandTargetScope, NativeMethodKeys, HiddenActions, SourcesScope, CheckoutRoot, ManagedSessionScreen[SessionThreadSidebar], actions=(MainAction,), scopes={HiddenActions: (SessionNavigationAction,)}, can_focus=False):
    presentation: OperationalSessionPresentation

    @property
    def operational_sources(self) -> OperationalSessionSources:
        return self.presentation.sources

    @operational_sources.setter
    def operational_sources(self, sources: OperationalSessionSources) -> None:
        self.presentation.sources = sources

    @property
    def operational_binding(self) -> AgentConnection:
        return self.presentation.operational_binding

    @property
    def initial_editing_mode(self) -> EditingMode:
        return self.presentation.initial_editing_mode

    AUTO_FOCUS = "Conversation Prompt TextArea"

    COMMANDS = set(SessionCommands.members_with(SessionCommands))

    BINDING_GROUP_TITLE = "Screen"
    busy_count = var(0)
    conversation: Conversation = getters.query_one(Conversation)

    def keyboard_scopes(self) -> tuple[DeclaredWidgetActions, ...]:
        return self.content.keyboard_scopes(self)

    project_path = var[Checkout](Required())


    def __init__(
        self,
        project_path: Checkout,
        binding: AgentBinding = NoAgent(),
        session_pk: int | None = None,
        initial_prompt: str | None = None,
        *,
        settings_context: SettingsScopeContext = SettingsScopeContext.global_only(),
    ) -> None:
        self.settings_parent_context = settings_context
        super().__init__()
        self.set_reactive(MainScreen.project_path, project_path)
        self._agent_binding = binding
        self._identity = binding.initial_identity(NoThreadIdentity())
        self._session_pk = session_pk
        self._initial_prompt = initial_prompt
        self._project_panel: ProjectView = NO_PROJECT_VIEW
        self.content: ScreenContent = OpeningContent()
        self.presentation = OperationalSessionPresentation()

    def read_visible(self) -> PaintedRead:
        return self.content.read_visible(self)

    @classmethod
    def from_thread(
        cls, project: Checkout, root: str, target, binding: AgentBinding = NoAgent(),
        *, settings_context: SettingsScopeContext = SettingsScopeContext.global_only(),
    ) -> MainScreen:
        screen = cls(project, binding.for_session(FieldCodec.decode(AcpSessionId, target.name)),
                     settings_context=settings_context)
        screen.bind_thread(target, root)
        return screen

    def bind_thread(self, owner, root: str) -> None:
        with self.changing_identity():
            self._identity = ThreadIdentity(owner, root)

    def mailbox_sources(self) -> MailboxSessionSources:
        """Textual's mailbox sources, imported here so the bind path of a frontend without
        Textual's widgets never loads them."""
        return MailboxSessionSources()

    def identity_changed(self, previous) -> None:
        with self.rebind_configuration():
            if self.id is not None:
                self.app.session_tracker.bind_identity(
                    self.session_details.identity, previous.thread_name(), self.thread_identity.thread_name()
                )

    @classmethod
    def opening(cls, request, origin, app) -> MainScreen:
        # The request has only a name; bind the wire after its metadata read.
        screen = cls(
            request.project,
            origin.source.agent_for_opening(app.agent_binding).for_session(
                FieldCodec.decode(AcpSessionId, request.target)
            ),
            settings_context=request.settings_context,
        )
        screen.content = NavigatedOpeningContent()
        return screen

    async def prepare_presentation(self) -> None:
        # A warm-parked tab's widget tree is intact: skip the full prepare.
        conversation = self.presentation.widget
        if conversation is not None and conversation.is_mounted:
            await self.presentation.prepare(self)
            return
        await self.content.prepare(self)

    async def _prepare_content(self) -> None:
        content = self.content
        try:
            await self.presentation.prepare(self)
            await super().prepare_presentation()
            await self.thread_sidebar.prepare_presentation()
        except asyncio.CancelledError as error:
            content.finish(self, FailedContent(error))
            raise
        except Refused as error:
            content.finish(self, FailedContent(error))
        else:
            content.finish(self, ReadyContent())

    async def retire_presentation(self) -> None:
        # The departing scene is still committed here. Awaiting source/sidebar
        # retirement can publish a new layout which no longer contains it.
        await super().retire_presentation()
        await self.thread_sidebar.retire_presentation(self)
        await self.presentation.retire(self)

    def retained_native_presentations(self):
        resources = (
            [(self, self.presentation)] if self.presentation.widget is not None else []
        )
        sidebar = self.thread_sidebar
        if sidebar.panels_loaded:
            resources.append((self, sidebar))
        return tuple(resources)

    @property
    def session_disposition(self) -> SessionDisposition:
        return self.presentation.operational_binding.session_disposition

    session_details: SessionDetails

    """The registered entry supplies its existing details before mounting this view."""

    def make_conversation(self) -> Conversation:
        return self._agent_binding.make_conversation(
            partial(
                Conversation,
                self.project_path,
                session_pk=self._session_pk,
                session_title=self.session_details.initial_title,
                initial_prompt=self._initial_prompt,
                transcript=self.presentation.transcript,
            )
        )

    def watch_title(self, title: str) -> None:
        self.app.input_attention.update()

    def get_loading_widget(self) -> Widget:
        return self.settings.ui.throbber.widget(self)

    def pulse_loading_widget(self) -> Widget:
        return super().get_loading_widget()

    def quote_loading_widget(self, text: str) -> Widget:
        return FutureText(Content(text))

    def after_activation_callback(self):
        # The identity is updated by ACP's coordination notification and
        # cached on this screen. Resolving it through the wire here can
        # block the first frame of every navigation on store I/O.
        return self._project_panel.refresh_if_visible

    def make_thread_sidebar(self) -> SessionThreadSidebar:
        return SessionThreadSidebar(self)

    def compose(self) -> ComposeResult:
        with SessionBody():
            yield self.thread_sidebar
            with SessionContents():
                yield self.content.render(self)
                yield self.presentation.compose_content(self)

    def update_title(self) -> None:
        """The screen's title names the session and the project it presents."""
        self.title = f"{self.display_name} {format_path(self.project_path.path)}"

    async def wait_content_ready(self) -> None:
        if self._closing or self._closed:
            return
        await self.content.wait(self)

    async def close_presentation(self) -> None:
        self.content.close(self)
        await self.thread_sidebar.evict(self)
        await self.presentation.close(self)

    @handles(core_events.CommsUpdated)
    async def on_comms_updated(self, event: core_events.CommsUpdated) -> None:
        await self.dispatch(event.update)

    @handles(core_events.ExternalTranscriptChanged, core_events.SessionSelected)
    def external_transcript_changed(self, event: core_events.ExternalTranscriptChanged | core_events.SessionSelected) -> None:
        """A transcript's own source changed: its owner reads it, parked or not.

        A parked tab draws nothing, but its presentation still holds the source, and asking
        only while current dropped the change: the missed range was then read on return, which
        drew the newest page and the rest afterwards as one burst (Tristan, 2026-11-07). Which
        screens a publication is for belongs to the publication: SessionSelected answers "the
        arriving tab only", so this screen never classifies events by type.
        """
        if not event.refreshes(self):
            return
        self.presentation.external_transcript_changed()

    def bind_project(self, project: Checkout) -> None:
        """The accepted source and later coordination updates use one project owner."""
        if project != self.project_path:
            with self.rebind_configuration():
                self.project_path = project
                self._project_panel.show_project(project.path)
                self.update_title()
                self.link_context_changed()

    @handles(CoordinationChangedUpdate)
    async def on_coordination_update(self, event: CoordinationChangedUpdate) -> None:
        async with self.presentation.transcript.changing_source(self):
            with self.changing_identity():
                previous_root = self.coordination_root
                self._identity = ThreadIdentity(event.thread, event.wire_root)
                if previous_root != self.coordination_root:
                    self.link_context_changed()
                self.bind_project(event.worktree)
        await self.presentation.apply_coordination(self, event)

    @handles(core_events.AgentReady)
    async def on_session_attached(self, event: core_events.AgentReady) -> None:
        with self.changing_identity() as previous:
            self._identity = previous.with_session(event.session_id)
        await self.content.attached(self)

    @property
    def navigation_mode(self) -> str:
        assert self.id is not None
        return self.id

    def open_mcp_inventory(self) -> None:
        """Open an inert package-owned snapshot; never locate a source checkout."""
        self.app.push_screen(
            MCPInventoryScreen(
                self.project_path.path,
            )
        )

    async def toggle_irc(self) -> None:
        """Open the IRC feed as a native Toad session."""
        if self.id is not None:
            await self.open_sidebar_target(FeedTarget())

    @handles(SelectTarget)
    async def on_comms_select_target(self, event: SelectTarget) -> None:
        """Open channels and DMs through Toad's native session modes."""
        await self.open_sidebar_target(event.target)

    def can_navigate_session(self) -> bool:
        return self.id is not None

    @handles(input_events.ProjectDirectoryUpdated)
    async def on_project_directory_update(self) -> None:
        self._project_panel.invalidate()

    @on(DirectoryTree.FileSelected, ProjectDirectoryTree.__name__)
    async def on_project_directory_tree_selected(self, event: Tree.NodeSelected):
        event.stop()
        if (data := event.node.data) is not None:
            await self.open_file_preview(data.path)

    @on(ProjectDirectoryTree.InsertSelected)
    def on_project_path_insert(
        self, event: ProjectDirectoryTree.InsertSelected
    ) -> None:
        event.stop()
        self.conversation.insert_path_into_prompt(event.path)

    @on(ProjectSearchButton.Requested)
    def on_project_search_requested(self, event: ProjectSearchButton.Requested) -> None:
        event.stop()
        self.conversation.prompt.path_search.focus()

    async def open_file_preview(self, path: Path) -> None:
        await self.app.session_navigation.preview(path)

    @handles(core_events.Plan)
    async def on_acp_plan(self, event: core_events.Plan):
        self.thread_sidebar.update_plan(event.entries)

    @handles(SessionChangedEvent)
    def on_session_details_changed(self, event: SessionChangedEvent) -> None:
        if event.identity is self.session_details.identity:
            self.update_title()

    @handles(core_events.ThreadRowsChanged)
    def on_session_tabs_changed(self, event: core_events.ThreadRowsChanged) -> None:
        self.update_title()

    @property
    def named_session(self):
        """`SessionTitles`: this screen names its session once it is mounted under an id."""
        return self.session_details if self.id is not None else None

    @handles(core_events.SessionPathChanged)
    def on_session_path_changed(self, event: core_events.SessionPathChanged) -> None:
        if self.id is not None:
            self.app.session_tracker.update_session(self.session_details.identity, path=event.path)

    @on(Mount)
    def on_mount(self) -> None:
        self.observe_core(self.app.events)
        self.observe_core(self.app.coordination_access.events)
        self.observe_core(self.app.session_tracker.events)
        # Keep the screen-wide navigation row independent of sidebar geometry,
        # including when restoring a previously mounted owner tab.
        self.update_title()

    @on(OptionList.OptionHighlighted)
    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        if event.option.id is not None:
            self.conversation.prompt.suggest(event.option.id)

    def focus_sidebar_return(self) -> None:
        self.content.focus_sidebar_return(self)


    @on(SideBar.Dismiss)
    def on_side_bar_dismiss(self, message: SideBar.Dismiss):
        message.stop()
        self.content.focus_prompt(self, scroll_end=False)

    _agent_binding: AgentBinding = NoAgent()

    def agent_for_opening(self, default: AgentBinding) -> AgentBinding:
        return self._agent_binding.attached(default)

    def attach_agent_definition(self) -> AgentBinding:
        self._agent_binding = self._agent_binding.attached(
            self.app.agent_binding
        ).for_session(FieldCodec.decode(AcpSessionId, self.thread_identity.thread_name()))
        return self._agent_binding

    def use_mailbox(self) -> None:
        self._agent_binding = NoAgent()

    def matches_launch(self, agent_identity: str, session_id: AcpSessionId) -> bool:
        return self._agent_binding.matches_launch(self, agent_identity, session_id)
