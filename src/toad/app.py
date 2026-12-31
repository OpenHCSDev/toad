from __future__ import annotations
import asyncio
import json
import os
import signal
import sys
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from functools import cached_property, partial, singledispatchmethod
from inspect import isabstract
from pathlib import Path
from time import monotonic
from typing import Callable, Literal, Never, TypeVar

from acp import RequestError
from acp.schema import (
    AgentErrorMessage,
    AgentNotification,
    AgentRequest,
    AgentResponseMessage,
    ContentChunk,
    SessionNotification,
    TextContentBlock,
)
from agent_comms.execution.acp_failure import ACPFailure, RequestFailure
from agent_comms.execution.launch_runtime import LaunchRuntime
from agent_comms.execution.root_runtime import RootRuntime
from agent_comms.messaging.message_search_wire import MessageSearchHit
from python_introspect.nominal.field_codec import boundary_decoder
from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId
from agent_comms.projects.checkouts import Checkout
from toad.client.session_scope import HomeSessionOrigin
from toad.constants import WELCOME
from toad.navigation_context import NavigationOwner, NoNavigationOwner
from toad.navigation_target import FeedTarget, NavigationTarget, NoTarget
from toad.session_navigation import SessionNavigation
from toad.thread_identity import SessionIdentity

from formbridge.key_declarations import TextEntryMode
from metaclass_registry.declared_family import DeclaredFamily
from metaclass_registry.mro_dispatch import handles
from pydantic import TypeAdapter, ValidationError
from pyperclip import PyperclipException
from rich.console import RenderableType
from textual import events, on, work
from textual._clipboard import ClipboardContent
from textual._context import active_message_pump
from textual.command import DiscoveryHit, Hit, Hits, Provider
from textual.containers import ItemGrid, Vertical
from textual.events import Mount
from textual.screen import ModalScreen
from textual.widgets.option_list import Option
from textual.worker import Worker, active_worker, get_current_worker
from toad.acp.agent_log import AgentLog
from toad.client.command_palette import (
    CommandPaletteState,
    CommandPaletteView,
    run_palette_item,
)
from toad.client.history_entry import HistorySessionEntry
from toad.client.message_search import MessageSearchView
from toad.client.session_entry import NativeSessionEntry, PreviewSessionEntry
from toad.client.tab_identity.kinds import CommsTab
from toad.column_layout import ColumnLayout
from toad.configured_view import ConfiguredView
from toad.key_modes import ModalKeyMode
from toad.render_backend import PreparedRenderer, Renderer
from toad.render_processes import RenderProcessPool
from textual.app import App, ComposeResult
from textual.await_complete import AwaitComplete
from textual.notifications import Notify
from textual.reactive import Required, var
from textual.signal import Signal
from textual.widget import Widget
from textual.widgets import Input, LoadingIndicator, OptionList, Static, TextArea
from textual.widgets._footer import KeyGroup
from textual.widgets.markdown import Markdown

from toad import paths
from toad.keymap import KeyInvocationId, report_broken_keymap
from toad.screen_width import ScreenWidth
from toad.application_outcome import ApplicationOutcome, Ended, Succeeded
from toad.client.bus_selection import BusChoice, TailnetAnswer
from toad.client.connection import CoreConnection
from toad.client.transfers import CancellableExportProgress, CapturedSource, Transfer, TransferHost
from toad.client.local_connection import select_connection
from toad.core import events as core_events
from toad.core import input_events
from toad.screens.bus_choice import BusChoices
from toad.screens.comms import CommsScreen
from toad.screens.keymap import KeymapScreen
from toad.screens.main import MainScreen
from toad.screens.modal import DismissibleShadedScreen, ModalPanel
from toad.screens.session_view import SessionBody, SessionContents, SessionView
from toad.screens.settings import SettingsScreen
from toad.screens.team import TeamPage
from toad.session_actions import ReturnToViewAction
from toad.session_host import SessionEntries, SessionNavigator, WorkspaceViews
from toad.settings_schema import SETTINGS
from toad.sidebar_placement import LeftSidebarEdge, RightSidebarEdge, SidebarEdge
from toad.widgets.acting_button import FillActingButton
from toad.widgets.file_viewer import FileViewer, ImageViewer
from toad.launch_binding import AgentBinding
from toad.launch_opening import LaunchOpening, NoLaunchOpening
from toad.native_style import (
    AutoHeight,
    Borderless,
    EllipsisMutedStatic,
    OneRow,
    TransparentBackground,
)
from toad.render_backend import RenderTask
from toad.application_lifetime import TerminalApplicationLifetime
from toad.client.application import ClientApplication
from toad.client.resource_release import AsyncResourceRelease
from toad.screens import comms, main  # noqa: F401 - register widget classes
from toad.screens.workspace import SessionHost, WorkspaceScreen
from toad.session_scope import SessionScope
from toad.client.tab_identity import SessionTabIdentity, TabIdentity
from toad.terminal_attention import TerminalAttention
from toad.widgets.comms_command_dialog import ScreenCommandOrigin
from toad.widgets.comms_sidebar import CommsSidebar
from toad.widgets.prompt import PromptTextArea
from toad.widgets.side_bar import SideBar, SideBarCollapsible
from toad.client.application_actions import (
    ApplicationAction,
    ReplacesFrameworkAction,
    SystemApplicationAction,
    ViewMenuAction,
    WorkspaceKeyAction,
)
from toad.widget_actions import DeclaredWidgetActions, TogglesIrc
from toad.widgets import tool_call  # noqa: F401 - register widget classes
from toad.widgets.comms_transfer import TransferDialog, WireExportProgressView
from toad.widgets.sidebar_panel import AsyncPreviewPanel
from toad.work_preparation import BoundedSlotRunner, PreparationRuntime
from toad.workspace_chrome import WorkspaceChrome
from toad.comms_host import CommsHost
from toad.client.connection import Observing


class WelcomeScreen(
    TogglesIrc,
    HomeSessionOrigin,
    SessionView,
    can_focus=False,
):
    def __init__(self) -> None:
        super().__init__()
        self.project_path = self.app.project_dir

    def home_identity_read(self, identity: SessionIdentity) -> None:
        with self.changing_identity():
            self._identity = identity

    async def toggle_irc(self) -> None:
        await self.open_sidebar_target(FeedTarget())


class WorkspaceSource(DeclaredFamily, affix="WorkspaceSource"):
    """Owns the selected view, including closing it outside the workspace."""

    @abstractmethod
    def matches(self, view: SessionScope) -> bool: ...

    def current(self, view: object) -> bool:
        return False

    def shown(self, view: SessionScope) -> bool:
        return False

    def keyboard_scopes(self) -> tuple[DeclaredWidgetActions, ...]:
        """A detached source contributes no session keyboard controls."""
        return ()

    async def retire(self) -> WorkspaceSource:
        return self

    async def park_for_switch(self) -> WorkspaceSource:
        """Park for a warm tab switch.  Default: full retire."""
        return await self.retire()

    @abstractmethod
    def hide(self) -> None: ...

    @abstractmethod
    def commands(self) -> set: ...

    @abstractmethod
    def coordination_root(self): ...

    @abstractmethod
    def focus_sidebar_return(self) -> None: ...

    def publication(self, sessions: WorkspaceSessions) -> VisiblePublication:
        """A source that is not the active one publishes no view."""
        return VisiblePublication()

    @abstractmethod
    def navigation_owner(self, sessions: WorkspaceSessions) -> NavigationOwner:
        """The view the shared channels sidebar and DM entry points open through."""

    @abstractmethod
    def sidebars(self) -> tuple[SideBar, ...]:
        """Native sidebar membership belongs to this logical source."""
        ...


class DetachedWorkspaceSource(WorkspaceSource):
    view = None
    identity = "workspace"

    def matches(self, view):
        return False

    def hide(self) -> None:
        pass

    def commands(self):
        return set()

    def coordination_root(self):
        return None

    def focus_sidebar_return(self) -> None:
        """A detached workspace has no return target."""

    def navigation_owner(self, sessions: WorkspaceSessions) -> NavigationOwner:
        return NoNavigationOwner(sessions.app)

    def sidebars(self) -> tuple[SideBar, ...]:
        return ()


class BoundWorkspaceSource(WorkspaceSource):
    def __init__(self, view: SessionScope) -> None:
        self.view = view

    @property
    def identity(self):
        return self.view.id

    def matches(self, view):
        return self.view is view

    def navigation_owner(self, sessions: WorkspaceSessions) -> NavigationOwner:
        return self.view.navigation_owner

    async def retire(self):
        # Source retirement captures the departing reader from its committed
        # scene. Blurring or hiding first changes the widget's CSS state and
        # discards the document's source placement before its owner can take it.
        await self.view.retire_presentation()
        return ParkedWorkspaceSource(self.view)

    def hide(self) -> None:
        self.view.display = False

    def commands(self):
        return self.view.COMMANDS

    def coordination_root(self):
        return self.view.coordination_root

    def focus_sidebar_return(self) -> None:
        self.view.focus_sidebar_return()

    def sidebars(self) -> tuple[SideBar, ...]:
        return self.view.sidebars()

    def keyboard_scopes(self) -> tuple[DeclaredWidgetActions, ...]:
        return self.view.keyboard_scopes()


class ActiveWorkspaceSource(BoundWorkspaceSource, declared_name=None):
    """A bound workspace source currently selected in the workspace."""

    def current(self, view):
        return self.matches(view)

    def publication(self, sessions: WorkspaceSessions) -> VisiblePublication:
        """The selected view, while the workspace still holds it."""
        if self.identity in sessions.views:
            return ShownPublication(sessions.views[self.identity])
        return VisiblePublication()


class LoadingWorkspaceSource(ActiveWorkspaceSource):
    pass


class ShownWorkspaceSource(ActiveWorkspaceSource):
    def shown(self, view):
        return self.matches(view)

    async def park_for_switch(self):
        """Park the shown tab for a warm switch without full teardown.

        The transcript and binding stay live.  The full retire() is still
        used by eviction and lifecycle tests.
        """
        await self.view.app.workspace_chrome.native.park(self.view)
        return WarmParkedSource(self.view)


class WarmParkedSource(BoundWorkspaceSource):
    """A tab whose transcript and binding are still live after a warm switch."""

    async def park_for_switch(self):
        """Already parked warm — nothing to tear down."""
        return self


class ParkedWorkspaceSource(BoundWorkspaceSource):
    """A tab that was fully retired — needs full restore on next visit."""

    async def retire(self):
        return self


class SessionStartFailed(RuntimeError):
    """A session's own startup failed; the app has already shown that error."""


@dataclass(frozen=True)
class VisiblePublication:
    """What the workspace publishes when its source changes: this base publishes no view, so
    no root has a target in it. `ShownPublication` is the member that holds the selected view."""

    def target_for(self, root: Path) -> NavigationTarget:
        return NoTarget()


@dataclass(frozen=True)
class ShownPublication(VisiblePublication):
    """The selected view, published. The view owns its target and its root applicability; the
    target is derived live from it on read, never cached."""

    view: SessionScope

    def target_for(self, root: Path) -> NavigationTarget:
        return self.view.navigation_target if self.view.belongs_to_wire(root) else NoTarget()


class WorkspaceSessions(WorkspaceViews):
    def __init__(self, app: CommsHost[Observing]) -> None:
        self.app = app
        # Views the workspace always has; they are not tabs and never close.
        self.resident: dict[str, Callable[[SessionNavigation], SessionScope]] = {
            WELCOME: lambda sessions: WelcomeScreen()
        }
        self.views: dict[str, SessionScope] = {}
        self._source: WorkspaceSource = DetachedWorkspaceSource()
        self._publication = self._source.publication(self)

    def has_origin(self, identity: str) -> bool:
        return super().has_origin(identity) or identity in self.resident

    async def prepare(self, identity: str) -> SessionScope:
        if view := self.views.get(identity):
            return view
        await self.app._init_mode("workspace")
        sessions = self.app.session_navigation
        view = (sessions.get(identity) or self.resident[identity])(sessions)
        view.id = identity
        view.display = False
        self.views[identity] = view
        host = self.app.workspace_screen.query_one(SessionHost)
        await host.mount(view)
        if identity not in self.views:
            raise SessionStartFailed(identity)
        return view

    async def select(self, identity: str) -> SessionScope:
        destination = await self.prepare(identity)
        if self.source.shown(destination):
            return destination
        departing = self.source
        self.source = await departing.park_for_switch()
        # The preceding frame certifies the departing source. Revoke it before
        # LoadingWorkspaceSource admits any destination preparation callbacks.
        self.app.workspace_screen.frame_presentation.begin()
        self.source = LoadingWorkspaceSource(destination)
        # The arriving tree must participate in layout before its saved rows
        # can be prepared. Frames remain held by the navigation owner.
        departing.hide()
        destination.display = True
        await self.app.workspace_chrome.select(destination)
        await destination.prepare_presentation()
        destination.activate_session()
        if destination.AUTO_FOCUS:
            if target := destination.query_one_optional(destination.AUTO_FOCUS):
                target.focus(scroll_visible=False)
        self.source = ShownWorkspaceSource(destination)
        return destination

    async def retire(self) -> None:
        self.source = await self.source.retire()

    @property
    def source(self) -> WorkspaceSource:
        return self._source

    @source.setter
    def source(self, source: WorkspaceSource) -> None:
        """Every change to the selected source passes here: the selected view is published, and
        consumers derive its target from it on read."""
        self._source = source
        self._publication = source.publication(self)

    def navigation_owner(self) -> NavigationOwner:
        """Derived from the selected view, so a closed or non-navigating view never answers."""
        return self.source.navigation_owner(self)

    def owns(self, view: object) -> bool:
        return self.source.current(view)

    def visible_target(self, root: Path) -> NavigationTarget:
        """The selected logical destination, including while a modal covers its frame."""
        return self._publication.target_for(root)

    def target_for_mode(self, identity: str, root: Path) -> NavigationTarget:
        """Resolve a transition's destination from its original workspace view."""
        view = self.views.get(identity)
        return (
            view.navigation_target
            if view is not None and view.belongs_to_wire(root)
            else NoTarget()
        )

    def release_frame_callback(self, owner, callback) -> bool:
        """Admit mounted work through its original logical source binding.

        Hidden session mounts retain their same frame callback; workspace
        chrome has no session binding. The frame still owns widget attachment
        and terminal writes; the owner's message pump executes source I/O.
        """
        for view in owner.walk_ancestors(with_self=True):
            if isinstance(view, SessionScope):
                if not self.owns(view):
                    return False
                break
        owner.call_later(callback)
        return True

    def view_detached(self, view: SessionScope) -> None:
        if self.source.matches(view):
            self.source = DetachedWorkspaceSource()

    async def close(self, identity: str) -> None:
        if view := self.detach(identity):
            await self.finish(view)

    async def finish(self, view: SessionScope) -> None:
        self.composer_pool.release_matching(
            lambda host: view in host.ancestors_with_self, keep_draft=False
        )
        await view.close_presentation()
        await view.remove()

    async def aclose(self) -> None:
        """Finalize owned sources while their frame and operational bindings exist."""
        self.composer_pool.discard_all()
        await self.app.workspace_chrome.native.close()
        for view in tuple(self.views.values()):
            await view.close_presentation()
        self.source = DetachedWorkspaceSource()


class LogSource(DeclaredFamily, affix="LogSource"):
    """Sender identity; both directions use the same JSON message schema."""


class AgentLogSource(LogSource):
    """A message received from the agent."""


class ClientLogSource(LogSource):
    """A message sent by the client."""


@dataclass(frozen=True)
class LogRecord(ABC):
    raw: str

    @property
    @abstractmethod
    def event(self) -> str: ...

    @property
    def diagnostic(self) -> str | None:
        return None

    def collect(self, records: list[LogRecord], diagnostics: list[str]) -> None:
        if diagnostics:
            records.append(DiagnosticLogRecord("".join(diagnostics)))
            diagnostics.clear()
        records.append(self)

    def continued_by(self, records: tuple[LogRecord, ...]) -> tuple[LogRecord, ...]:
        return (self, *records)

    def with_diagnostic(self, previous: DiagnosticLogRecord) -> tuple[LogRecord, ...]:
        return (previous, self)

    @classmethod
    def decode(cls, raw: str) -> LogRecord:
        """Decode the JSON written by AgentProcess for either sender."""
        tag, separator, body = raw.partition("] ")
        if not separator or not tag.startswith("["):
            return DiagnosticLogRecord(raw)
        try:
            source = LogSource.member_named(tag[1:])
        except ValueError:
            return DiagnosticLogRecord(raw)
        try:
            return LOG_MESSAGE.validate_json(body, strict=True).log_record(raw, source)
        except ValidationError as error:
            return UnparsedLogRecord(raw, str(error))


@dataclass(frozen=True)
class ProtocolLogRecord(LogRecord):
    source: type[LogSource]
    identity: str


@dataclass(frozen=True)
class ResponseLogRecord(ProtocolLogRecord):
    @property
    def event(self) -> str:
        return f"{self.source.declared_name} → response {self.identity}"


@dataclass(frozen=True)
class MethodLogRecord(ProtocolLogRecord):
    update: str

    @property
    def event(self) -> str:
        suffix = f" · {self.update}" if self.update else ""
        return f"{self.source.declared_name} → {self.identity}{suffix}"


@dataclass(frozen=True)
class FailureLogRecord(ProtocolLogRecord):
    observation: ACPFailure

    @property
    def event(self) -> str:
        code = f" · ACP code {self.observation.code}" if self.observation.code is not None else ""
        return f"{self.source.declared_name} → {self.identity} · {self.observation.title}{code}"

    @property
    def diagnostic(self) -> str:
        return f"{self.observation.title}\n{self.observation.description}\n\n{self.observation.action}"


class DiagnosticLogRecord(LogRecord):
    def collect(self, records: list[LogRecord], diagnostics: list[str]) -> None:
        diagnostics.append(self.raw)

    def continued_by(self, records: tuple[LogRecord, ...]) -> tuple[LogRecord, ...]:
        return (*records[0].with_diagnostic(self), *records[1:])

    def with_diagnostic(self, previous: DiagnosticLogRecord) -> tuple[LogRecord, ...]:
        return (DiagnosticLogRecord(previous.raw + self.raw),)

    @property
    def event(self) -> str:
        return self.raw.rstrip("\r\n")

    @property
    def diagnostic(self) -> str:
        return "Process diagnostics\n" + self.event


@dataclass(frozen=True)
class UnparsedLogRecord(LogRecord):
    reason: str

    @property
    def event(self) -> str:
        return self.reason + " — select Raw to inspect the original record"

    @property
    def diagnostic(self) -> str:
        return self.event + "\n" + self.raw.rstrip("\r\n")


class RecordFragment(LogRecord):
    @property
    def event(self) -> str:
        return "Long record continues on another page — select Raw or Earlier"

    @property
    def diagnostic(self) -> str:
        return self.event


class ErrorLogMessage(AgentErrorMessage):
    def log_record(self, raw: str, source: type[LogSource]) -> LogRecord:
        return FailureLogRecord(raw, source, str(self.id), RequestFailure.from_error(
            RequestError(**self.error.model_dump()),
        ).failure)


class SessionUpdateLogMessage(AgentNotification):
    method: Literal["session/update"]
    params: SessionNotification

    def log_record(self, raw: str, source: type[LogSource]) -> LogRecord:
        record = MethodLogRecord(raw, source, self.method, self.params.update.session_update)
        return SessionContentLog(record).render(self.params.update)


class RequestLogMessage(AgentRequest, AgentNotification):
    """The SDK request fields share notification display behavior."""

    def log_record(self, raw: str, source: type[LogSource]) -> LogRecord:
        return MethodLogRecord(raw, source, self.method, "")


class ResultLogMessage(AgentResponseMessage):
    def log_record(self, raw: str, source: type[LogSource]) -> LogRecord:
        return ResponseLogRecord(raw, source, str(self.id))


LOG_MESSAGE = TypeAdapter(
    ErrorLogMessage | SessionUpdateLogMessage | RequestLogMessage | RequestLogMessage | ResultLogMessage
)


class SessionContentLog:
    """Typed session content owns the textual agent-error convention."""

    def __init__(self, record: MethodLogRecord) -> None:
        self.record = record

    @singledispatchmethod
    def render(self, content: object) -> LogRecord:
        return self.record

    @render.register
    def chunk(self, update: ContentChunk) -> LogRecord:
        return self.render(update.content)

    @render.register
    def text(self, content: TextContentBlock) -> LogRecord:
        if content.text.startswith("[agent error] "):
            return FailureLogRecord(
                self.record.raw, self.record.source, self.record.identity,
                ACPFailure.from_detail(None, content.text.removeprefix("[agent error] ")),
            )
        return self.record


def decode_records(data: bytes, *, leading_fragment: bool, trailing_fragment: bool) -> tuple[LogRecord, ...]:
    lines = data.decode("utf-8", errors="replace").splitlines(keepends=True)
    records: list[LogRecord] = []
    diagnostics: list[str] = []
    for index, line in enumerate(lines):
        if (index == 0 and leading_fragment) or (index == len(lines) - 1 and trailing_fragment):
            record = RecordFragment(line)
        else:
            record = LogRecord.decode(line)
        record.collect(records, diagnostics)
    if diagnostics:
        records.append(DiagnosticLogRecord("".join(diagnostics)))
    return tuple(records)


@dataclass(frozen=True)
class LogPage:
    start: int
    end: int
    total: int
    raw: bytes
    records: tuple[LogRecord, ...]

    @classmethod
    def read(cls, path: Path, budget: int, before: int | None = None) -> LogPage:
        if budget < 1:
            raise ValueError("Log page budget must be positive")
        with path.open("rb") as stream:
            total = stream.seek(0, 2)
            end = total if before is None else min(max(0, before), total)
            start = max(0, end - budget)
            leading = False
            if start:
                stream.seek(start - 1)
                leading = stream.read(1) != b"\n"
            stream.seek(start)
            data = stream.read(end - start)
        if leading:
            boundary = data.find(b"\n")
            if 0 <= boundary < len(data) - 1:
                # The preceding complete record belongs to Earlier, whose end
                # now includes its newline. Nothing is discarded from the log.
                start += boundary + 1
                data = data[boundary + 1 :]
                leading = False
        trailing = end < total and bool(data) and not data.endswith(b"\n")
        records = decode_records(data, leading_fragment=leading, trailing_fragment=trailing)
        return cls(start, end, total, data, records)

    def extended(self, path: Path, budget: int) -> LogPage:
        """This page brought up to the end of the log.

        The same page when nothing was written; this page with the complete
        lines written after it; or the latest page when this one is not the
        log's end, the log was replaced, or the page outgrew twice the budget.
        """
        with path.open("rb") as stream:
            total = stream.seek(0, 2)
            if total == self.total:
                return self
            if self.end != self.total or total < self.end or total - self.start > 2 * budget:
                return self.read(path, budget)
            stream.seek(self.end)
            data = stream.read(total - self.end)
        # A line still being written is read once it is complete.
        data = data[: data.rfind(b"\n") + 1]
        if not data:
            return self
        records = decode_records(data, leading_fragment=False, trailing_fragment=False)
        earlier = self.records
        if earlier:
            records = earlier[-1].continued_by(records)
            earlier = earlier[:-1]
        end = self.end + len(data)
        return LogPage(self.start, end, end, self.raw + data, earlier + records)


class LogView(DeclaredFamily, affix="LogView"):
    # Where the latest record is drawn: at the end of the text, or at its start.
    def newest_cursor(self, area):
        """Cursor position for the newest log entry in this view."""
        return area.document.end

    def scroll_to_newest(self, area):
        """Scroll the log area to the newest entry in this view."""
        return area.scroll_end

    def at_newest_scroll(self, area):
        """Whether the log area is scrolled to its newest end."""
        return area.scroll_y >= area.max_scroll_y

    @abstractmethod
    def render(self, page: LogPage) -> str: ...

    @classmethod
    def label(cls) -> str:
        return cls.declared_name.replace("_", " ").title()


class ErrorsLogView(LogView):
    def newest_cursor(self, area):
        return (0, 0)

    def scroll_to_newest(self, area):
        return area.scroll_home

    def at_newest_scroll(self, area):
        return area.scroll_y <= 0

    def render(self, page: LogPage) -> str:
        errors = dict.fromkeys(record.diagnostic for record in reversed(page.records) if record.diagnostic)
        return "\n\n────────────────────\n\n".join(errors) or (
            "No decoded failures or process diagnostics on this page. "
            "Select Earlier, Events or Raw to inspect other records."
        )


class EventsLogView(LogView):
    def render(self, page: LogPage) -> str:
        return "\n\n".join(record.event for record in page.records)


class RawLogView(LogView):
    def render(self, page: LogPage) -> str:
        return page.raw.decode("utf-8", errors="replace")


class LogLine(OneRow, EllipsisMutedStatic):
    """One muted, single-row line above or below the log."""


class LogStatus(LogLine):
    """What the shown page holds, or why it could not be read."""


class LogControls(AutoHeight, ItemGrid):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.grid_rows = "3"


class LogButton(FillActingButton):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.min_width = 0


class LogViewButton(LogButton):
    """Shows the log through its view kind."""

    def __init__(self, kind: type[LogView]) -> None:
        super().__init__(kind.label())
        self.kind = kind

    async def act(self) -> None:
        self.query_ancestor(AcpLogPreview).select_view(self.kind)


class LogWrapButton(LogButton):
    """Switches soft wrap."""

    async def act(self) -> None:
        self.query_ancestor(AcpLogPreview).toggle_wrap(self)


class LogEarlierButton(LogButton):
    """Reads the page before the shown one."""

    async def act(self) -> None:
        self.query_ancestor(AcpLogPreview).earlier()


class LogLatestButton(LogButton):
    """Reads the newest page again."""

    async def act(self) -> None:
        self.query_ancestor(AcpLogPreview).latest()
        self.styles.height = 3


class LogText(Borderless, TextArea):
    """Its look is its bases."""


class PageRead(ABC):
    """Where the page a preview draws next comes from."""

    @abstractmethod
    async def page(self, path: Path) -> LogPage:
        """The page to draw; a file read runs off the UI thread."""

    async def draw(self, preview: AcpLogPreview, page: LogPage) -> None:
        await preview.draw(page, following=False)


class LatestRead(PageRead):
    """The log's newest page (Latest, and the first page shown)."""

    async def page(self, path: Path) -> LogPage:
        return await asyncio.to_thread(LogPage.read, path, FileViewer.MAX_BYTES)


@dataclass(frozen=True)
class EarlierRead(PageRead):
    """The page that ends where the shown one starts (Earlier)."""

    before: int

    async def page(self, path: Path) -> LogPage:
        return await asyncio.to_thread(LogPage.read, path, FileViewer.MAX_BYTES, self.before)


@dataclass(frozen=True)
class FollowedRead(PageRead):
    """The shown page brought up to the log's end; drawn only when something was written."""

    shown: LogPage

    async def page(self, path: Path) -> LogPage:
        return await asyncio.to_thread(self.shown.extended, path, FileViewer.MAX_BYTES)

    async def draw(self, preview: AcpLogPreview, page: LogPage) -> None:
        if page is not self.shown:
            await preview.draw(page, following=True)


@dataclass(frozen=True)
class ShownPageRead(PageRead):
    """The shown page again, drawn in another view; nothing is read."""

    shown: LogPage

    async def page(self, path: Path) -> LogPage:
        return self.shown


class ShownLog(ABC):
    """What a preview shows of its log: a page, or none while its first read runs and
    after a read failed."""

    @abstractmethod
    def follow(self, preview: AcpLogPreview) -> None:
        """Read what was written since, while the shown page reaches the log's end."""

    @abstractmethod
    def redraw(self, preview: AcpLogPreview) -> None:
        """Draw the shown page again in the preview's current view."""

    @abstractmethod
    def earlier(self, preview: AcpLogPreview) -> None:
        """Read the page before the shown one."""


class NoLogShown(ShownLog):
    def follow(self, preview: AcpLogPreview) -> None:
        """No page has an end to follow."""

    def redraw(self, preview: AcpLogPreview) -> None:
        """No page to draw again."""

    def earlier(self, preview: AcpLogPreview) -> None:
        """No page to read before."""


@dataclass(frozen=True)
class LogShown(ShownLog):
    page: LogPage

    def follow(self, preview: AcpLogPreview) -> None:
        if self.page.end == self.page.total and preview.newest_in_view():
            preview.present(FollowedRead(self.page))

    def redraw(self, preview: AcpLogPreview) -> None:
        preview.present(ShownPageRead(self.page))

    def earlier(self, preview: AcpLogPreview) -> None:
        preview.load_page(EarlierRead(self.page.start))


class AcpLogPreview(AsyncPreviewPanel):
    """One page of an agent's log, kept up to date while its latest record is in view.

    The file is read off the UI thread. Text enters the text area a slice per
    loop turn, so a full page never holds a frame.
    """

    # Characters drawn per loop turn (about 2 ms of wrapping).
    SLICE = 8 * 1024
    FOLLOW_INTERVAL = 1.0

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self.shown: ShownLog = NoLogShown()
        self.view: LogView = ErrorsLogView()
        # The text the area holds in full; empty while a draw is under way.
        self._drawn = ""
        self._ready = asyncio.Event()
        self._read_worker: Worker[None] | None = None

    def compose(self) -> ComposeResult:
        path = LogLine(str(self.path), markup=False)
        path.tooltip = str(self.path)
        yield path
        with LogControls(min_column_width=12, regular=True):
            for kind in LogView.members_with(LogView):
                yield LogViewButton(kind)
            yield LogWrapButton("Wrap: on")
            yield LogEarlierButton("Earlier")
            yield LogLatestButton("Latest ↻")
        yield LogText(
            "Loading log…",
            read_only=True,
            soft_wrap=True,
            tooltip="Select text to copy. Wrap off: Home/End, arrows or horizontal scrollbar.",
        )
        yield LogStatus("", markup=False)

    @on(Mount)
    def on_mount(self) -> None:
        self.load_page(LatestRead())
        self.query_one(TextArea).focus()
        self.set_interval(self.FOLLOW_INTERVAL, self.read_new_lines)

    async def reveal(self, position):
        await self.wait_ready()
        if self.is_attached:
            position.reveal(self.query_one(TextArea))

    def load_page(self, read: PageRead) -> None:
        self.query_one(LogStatus).update("Reading log…")
        self.present(read)

    def read_new_lines(self) -> None:
        """Read what was written since, while the log's end is shown and its latest record is in view."""
        self.shown.follow(self)

    def newest_in_view(self) -> bool:
        """No draw is under way and the newest record is in view."""
        return self._ready.is_set() and self._at_newest()

    def present(self, read: PageRead) -> None:
        """Draw the page `read` answers."""
        self._ready.clear()
        self._read_worker = self._read_and_draw(read)

    @work(group="acp-log-read", exclusive=True)
    async def _read_and_draw(self, read: PageRead) -> None:
        try:
            page = await read.page(self.path)
            if self.is_attached:
                await read.draw(self, page)
        except OSError as error:
            if self.is_attached:
                self.shown, self._drawn = NoLogShown(), ""
                self.query_one(TextArea).load_text(f"Unable to read log: {error}")
                self.query_one(LogStatus).update("Log read failed. Select Latest to try reading again.")
                self.query_one(LogEarlierButton).disabled = True
        finally:
            if get_current_worker() is self._read_worker:
                self._ready.set()

    async def draw(self, page: LogPage, following: bool) -> None:
        area = self.query_one(TextArea)
        in_view = following and self._at_newest()
        text = self.view.render(page)
        drawn, self._drawn, self.shown = self._drawn, "", LogShown(page)
        if drawn and text.startswith(drawn):
            rest = text[len(drawn):]
        else:
            area.load_text(text[:self.SLICE])
            rest = text[self.SLICE:]
        self.query_one(LogStatus).update(
            f"{self.view.label()} · bytes {page.start:,}–{page.end:,} of {page.total:,} · "
            "Select text to copy. Wrap off: Home/End, arrows or horizontal scrollbar."
        )
        self.query_one(LogEarlierButton).disabled = page.start == 0
        for button in self.query(LogViewButton):
            button.variant = ("default", "primary")[button.kind is type(self.view)]
        for start in range(0, len(rest), self.SLICE):
            # Other work, input and paint run between slices.
            await asyncio.sleep(0)
            area.insert(rest[start:start + self.SLICE], area.document.end)
        # Drawing is not an edit to undo.
        area.history.clear()
        self._drawn = text
        if not following:
            # While following, the reader's cursor and selection stay where they are.
            area.move_cursor(self.view.newest_cursor(area))
        if not following or in_view:
            (self.view.scroll_to_newest(area))(animate=False)

    def _at_newest(self) -> bool:
        area = self.query_one(TextArea)
        return self.view.at_newest_scroll(area)

    def select_view(self, kind: type[LogView]) -> None:
        self.view = kind()
        self.shown.redraw(self)
        self.query_one(TextArea).focus()

    def toggle_wrap(self, button: LogWrapButton) -> None:
        text = self.query_one(TextArea)
        text.soft_wrap = not text.soft_wrap
        button.label = "Wrap: on" if text.soft_wrap else "Wrap: off"
        text.focus()

    def earlier(self) -> None:
        self.shown.earlier(self)

    def latest(self) -> None:
        self.load_page(LatestRead())


class OpenUrlAction(SystemApplicationAction):
    """Open a link in the user's browser, through the terminal driver like every other link."""

    def __init__(self, url: str) -> None:
        self.url = url

    @classmethod
    def parse(cls, parameters: tuple[object, ...]) -> OpenUrlAction:
        match parameters:
            case (str() as url,):
                return cls(url)
        raise ValueError("open_url requires one URL")

    def apply(self, app) -> None:
        app.open_url(self.url)


class SetFooterAction(SystemApplicationAction):
    def __init__(self, visible: bool) -> None:
        self.visible = visible

    @classmethod
    def parse(cls, parameters: tuple[object, ...]) -> SetFooterAction:
        match parameters:
            case (bool() as visible,):
                return cls(visible)
        raise ValueError("set_footer requires one boolean")

    async def apply(self, app) -> None:
        app.saved_settings.set(SETTINGS.ui.footer, self.visible)
        await app.saved_settings.save()
        app.notify(
            (
                "Footer shortcut bar shown"
                if self.visible
                else "Footer shortcut bar hidden"
            ),
            title="Interface",
        )


class ToggleFooterAction(ViewMenuAction):
    """Toggle the key-shortcut bar at the bottom of Toad."""

    def label(self, app) -> str:
        return (
            "Hide footer shortcut bar"
            if app.settings.ui.footer
            else "Show footer shortcut bar"
        )

    async def apply(self, app) -> None:
        await SetFooterAction(not app.settings.ui.footer).apply(app)


class HelpQuitAction(ReplacesFrameworkAction, SystemApplicationAction):
    keys = {TextEntryMode: ("ctrl+c",)}
    priority = False

    @classmethod
    def exclusive_claims[Binding](cls, bindings: tuple[Binding, ...]) -> tuple[Binding, ...]:
        return ()

    async def apply(self, app) -> None:
        app.application.confirm_quit()


class VimSidebarAction(WorkspaceKeyAction, declared_name=None):
    side: type[SidebarEdge]

    async def apply(self, app) -> None:
        app.workspace_chrome.toggle_sidebar(self.side)


class VimLeftSidebarAction(VimSidebarAction):
    """Toggle the sidebars on the left edge."""
    keys = {ModalKeyMode: ("ctrl+shift+h",)}
    side = LeftSidebarEdge


class VimRightSidebarAction(VimSidebarAction):
    """Toggle the sidebars on the right edge."""
    keys = {ModalKeyMode: ("ctrl+shift+l",)}
    side = RightSidebarEdge


class ApplicationCommands(CommandPaletteView, Provider):
    """Discovery and search derive the same shared `CommandPaletteState` as Qt."""

    async def search(self, query: str) -> Hits:
        matcher = self.matcher(query)
        for item in CommandPaletteState.entries(self.app):
            text = f"[{item.category}] {item.label}" if item.category != "Action" else item.label
            if score := matcher.match(text):
                yield Hit(
                    score,
                    matcher.highlight(text),
                    partial(run_palette_item, item),
                    help=item.description,
                )

    async def discover(self) -> Hits:
        for item in CommandPaletteState.entries(self.app):
            text = f"[{item.category}] {item.label}" if item.category != "Action" else item.label
            yield DiscoveryHit(text, partial(run_palette_item, item), help=item.description)


class MessageSearchScreen(MessageSearchView, DismissibleShadedScreen, ModalScreen[None]):
    """Modal full-text message search across bus conversations for Textual."""

    def __init__(self) -> None:
        super().__init__()
        self.init_message_search("#any")
        self._shown_hits: list[MessageSearchHit] = []

    def compose(self) -> ComposeResult:
        with ModalPanel():
            with Vertical():
                yield Input(placeholder=self.SEARCH_PLACEHOLDER, id="msg-search-input")
                yield OptionList(id="msg-search-results")
                yield Static(self.SEARCH_IDLE_STATUS, id="msg-search-status")

    def on_mount(self) -> None:
        self.query_one("#msg-search-input", Input).focus()

    @on(Input.Submitted, "#msg-search-input")
    def _on_submitted(self, event: Input.Submitted) -> None:
        self.run_worker(
            self.execute_search(
                event.value,
                lambda: self.active_core(self.app),
                self.app.preparation.run_thread,
            ),
            exclusive=True,
            group="message-search",
        )

    @on(OptionList.OptionSelected, "#msg-search-results")
    def _on_hit_selected(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if 0 <= idx < len(self._shown_hits):
            hit = self._shown_hits[idx]
            self.dismiss(None)
            self.invoke_hit_navigation(self.app, hit)

    def apply_search_results(
        self,
        rows: tuple[tuple[MessageSearchHit, str], ...],
        summary: str,
    ) -> None:
        options = self.query_one("#msg-search-results", OptionList)
        options.clear_options()
        self._shown_hits = [hit for hit, _label in rows]
        for _hit, label in rows:
            options.add_option(Option(label))
        self.query_one("#msg-search-status", Static).update(summary)

    def present_search_error(self, message: str) -> None:
        self.query_one("#msg-search-status", Static).update(message)


class FileContents(ColumnLayout, SessionContents):
    def apply_layout_preferences(self):
        super().apply_layout_preferences()
        self.apply_column_layout()


class FilePreviewScreen(ConfiguredView, SessionView, can_focus=False, actions=(ReturnToViewAction,)):
    # FilePreview scrolls in its body (1325acc3), so the body takes focus and the close key.
    AUTO_FOCUS = "TextArea, FilePreview > VerticalScroll"
    def __init__(self, path: Path, content: Callable[[], Widget]) -> None:
        super().__init__(name=path.name)
        self.project_path = path.parent
        self.preview = content()

    @property
    def project_root(self) -> Path:
        return self.project_path

    def compose(self) -> ComposeResult:
        with SessionBody():
            yield self.thread_sidebar
            with FileContents():
                yield self.preview


class TextualSessionEntry(SessionEntries):
    """The Textual app's entry family."""


class TextualNativeSessionEntry(TextualSessionEntry, NativeSessionEntry, shows=(SessionTabIdentity,)):
    """An agent or mailbox session, viewed in a Textual MainScreen."""

    @staticmethod
    def session_view(
        app,
        project: Checkout,
        binding: AgentBinding,
        *,
        session_pk: int,
        initial_prompt: str | None = None,
    ) -> MainScreen:
        return MainScreen(project, binding, session_pk=session_pk, initial_prompt=initial_prompt)


class TextualHistorySessionEntry(TextualSessionEntry, HistorySessionEntry, shows=(CommsTab,)):
    """The shared conversation entry, viewed in a Textual CommsScreen."""

    def __call__(self, sessions: SessionNavigator):

        key = self.key
        return CommsScreen(
            project_path=self.project,
            identity=self.viewer_identity,
            conversation=key.conversation,
            wire_root=key.root,
            settings_context=self.initial_settings_context,
        )


class TextualAcpLogSessionEntry(
    TextualSessionEntry,
    PreviewSessionEntry,
    shows=(AgentLog,),
):
    """An agent's ACP log, viewed in a Textual FilePreviewScreen."""

    def content(self):

        return AcpLogPreview(self.path)

    def __call__(self, sessions: SessionNavigator):

        return FilePreviewScreen(self.path, self.content)

    @property
    def title(self) -> str:
        return f"ACP log · {self.path.stem}"


class TextualOwners(Renderer):
    """A Textual consumer owns its message pump and Worker; detached work never borrows them."""

    def native_owners(self) -> tuple[ContextVar, ...]:
        return (active_message_pump, active_worker)

class TextualRenderProcessPool(TextualOwners, RenderProcessPool):
    """The render process pool, run under a Textual app."""

class TextualPreparedRenderer(TextualOwners, PreparedRenderer):
    """Shared preparation, run under a Textual app."""

class Clipboard(DeclaredFamily, affix="Clipboard"):
    @classmethod
    def for_platform(cls) -> Clipboard:
        import pyperclip

        native_copy, native_paste = pyperclip.determine_clipboard()
        return (
            SystemClipboard(native_copy, native_paste)
            if native_copy
            else TerminalClipboard()
        )

    @abstractmethod
    def publish(self, app: App, text: str) -> Clipboard: ...

    def read(self, app: App) -> ClipboardContent:
        return app.clipboard_content

    async def paste(self, app: App) -> ClipboardContent:
        return await asyncio.to_thread(self.read, app)


class SystemClipboard(Clipboard):
    def __init__(
        self, native_copy: Callable[[str], None], native_paste: Callable[[], str]
    ) -> None:
        self.native_copy = native_copy
        self.native_paste = native_paste

    def publish(self, app: App, text: str) -> Clipboard:
        try:
            self.native_copy(text)
        except OSError, PyperclipException:
            return TerminalClipboard().publish(app, text)
        return self

    def read(self, app: App) -> ClipboardContent:
        try:
            return ClipboardContent(self.native_paste())
        except OSError, PyperclipException:
            return super().read(app)


class TerminalClipboard(Clipboard):
    def publish(self, app: App, text: str) -> Clipboard:
        App.publish_clipboard(app, text)
        return self


RenderResultT = TypeVar("RenderResultT")




class ToadLoadingIndicator(TransparentBackground, LoadingIndicator):
    """Loading shows over the widget it replaces without a tinted backdrop."""


class ToadApp(DeclaredWidgetActions, CommsHost[Observing], ClientApplication, TransferHost, actions=(ApplicationAction,), inherit_bindings=False):
    """The top level app."""

    COMMANDS = {ApplicationCommands}
    MODES = {"workspace": WorkspaceScreen}
    session_entries = TextualSessionEntry
    lifetime_kind = TerminalApplicationLifetime
    application: TerminalApplicationLifetime
    BINDING_GROUP_TITLE = "System"
    ALLOW_IN_MAXIMIZED_VIEW = ""

    project_dir = var[Checkout](Required())
    show_sessions = var(False)

    HORIZONTAL_BREAKPOINTS: list[tuple[int, str]] = [
        (mode, f"-{mode.name.lower()}") for mode in ScreenWidth
    ]

    PAUSE_GC_ON_SCROLL = True


    def show_transfer_dialog(self, kind: type[Transfer], selected: CapturedSource) -> None:
        self.push_screen(TransferDialog.for_kind(kind)(selected),
                         callback=partial(self.transfer_submitted, selected))

    def start_transfer_task(self, request: Transfer, selected: CapturedSource) -> None:
        self.run_worker(request.execute(self, selected),
                        group=f"transfer-{id(type(request))}", exclusive=True)

    @asynccontextmanager
    async def export_progress(self) -> AsyncIterator[CancellableExportProgress]:
        progress = WireExportProgressView()
        try:
            await self.mount(progress)
            yield progress
        finally:
            progress.cancel()
            await progress.remove()

    @boundary_decoder
    def transfer_submitted(self, selected: CapturedSource, request: Transfer | None) -> None:
        if request is not None:
            self.start_transfer_task(request, selected)

    def __init__(
        self,
        agent_binding: AgentBinding,
        project_dir: Checkout,
        connection: CoreConnection,
        agent_session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId(),
        opening: LaunchOpening = NoLaunchOpening(),
    ) -> None:
        """Toad app.

        Args:
            agent_binding: The agent selected at startup.
            project_dir: Project directory.
            connection: Core transport selected by the launch owner.
        """
        self.preparation = PreparationRuntime(TextualRenderProcessPool(connection.helper_start))
        self._background_render = BoundedSlotRunner(1)
        self.initialize_client(agent_binding, connection, agent_session_id, opening)
        self.clipboard_transport = Clipboard.for_platform()
        self.input_attention = TerminalAttention(self)
        self._mode_switch_lock = asyncio.Lock()

        ImageViewer.prepare_terminal()
        super().__init__()
        # Each bus listing that is mounted hears the tailnet's answers (ListsBuses).
        self.tailnet_answers: Signal[TailnetAnswer] = Signal(self, "tailnet-answers")
        self._return_value: ApplicationOutcome = Ended(self.application.version)
        self.set_reactive(ToadApp.project_dir, project_dir)

    @handles(input_events.ChangeDirectory)
    def on_change_directory(self, event: input_events.ChangeDirectory) -> None:
        try:
            project = Checkout.checked(event.path)
        except (OSError, ValueError) as error:
            self.show_error(error, "Change directory")
            return
        self.project_dir = project

    @property
    def return_value(self) -> ApplicationOutcome:
        return self._return_value

    @boundary_decoder
    def exit(
        self, result: ApplicationOutcome | None = None, return_code: int = 0,
        message: RenderableType | None = None,
    ) -> None:
        """Textual's omitted result is a normal terminal ending."""
        super().exit(
            Ended(self.application.version) if result is None else result,
            return_code=return_code, message=message,
        )

    def succeed_onto(self, runtime: LaunchRuntime) -> Never:
        self.call_from_thread(self.exit, Succeeded(runtime))
        raise asyncio.CancelledError

    def tailnet_answered(self, answer: TailnetAnswer) -> None:
        self.tailnet_answers.publish(answer)

    def connection_for(self, choice: BusChoice) -> CoreConnection:
        """The connection the chosen bus's launch arguments name, read as a launch reads them."""
        return select_connection(list(choice.arguments(sys.argv[1:])))

    def relaunch(self) -> None:
        running = LaunchRuntime.running()
        self.exit(Succeeded(RootRuntime.attachment(
            self.coordination_access.selection.root, running,
        ).proceed(lambda: running, lambda runtime: runtime)))


    def _make_render_processes(self):
        """Textual-owning wrapper: a Textual consumer owns its message pump and Worker,
        so detached work never borrows those contexts (`TextualOwners`)."""
        return TextualPreparedRenderer(self.preparation)

    async def _close_all(self) -> None:
        # View release can fail. The application still owns its observation
        # pipe and process pools; an Unmount event may never follow that error.
        async with AsyncResourceRelease() as release:
            release.push_async_callback(self._background_render.aclose)
            release.callback(self.input_attention.close)
            release.callback(self.colours.stop)
            release.push_async_callback(self.close_client)

    def begin_frontend(self) -> None:
        # Mount runs inside Textual's batch, which draws no frame, and restored
        # tabs wait for drawn frames, so start runs beside mount, never inside it.
        self.application.begin()

    async def close_native_views(self) -> None:
        """Textual closes its screens and widgets, which release their views."""
        await self.workspace_sessions.aclose()
        await super()._close_all()

    async def prepare_background(self, task: RenderTask[RenderResultT]) -> RenderResultT:
        """Keep the background work slot occupied until the renderer really finishes."""
        return await self._background_render.run(
            lambda: self.render_processes.submit(task), name="background-render-preparation"
        )


    def settings_widgets(self, widget_type):
        roots = (*self.workspace_sessions.views.values(), *self.screen_stack)
        return {widget for root in roots for widget in root.walk_children(widget_type)}

    # Textual overrides of the hamburger capabilities declared on ClientApplication.
    # The default notice stays on the base so a Qt frontend still gets the menu item.

    def open_bus_switcher(self) -> None:
        self.push_screen(BusChoices(), lambda row: None if row is None else row.chosen(self))

    async def edit_settings(self) -> None:
        self.run_worker(self._edit_settings_worker)

    async def _edit_settings_worker(self) -> None:
        await self.push_screen_wait(SettingsScreen())
        await self.saved_settings.save()

    async def open_team_board(self) -> None:
        self.push_screen(TeamPage())

    async def open_keymap_browser(self) -> None:
        focused = frozenset(
            KeyInvocationId(invocation.key_identity())
            for node, bindings in self.screen._binding_chain
            for _key, binding in bindings if binding.state(self, node)
            for invocation in binding.invocations()
        )
        self.push_screen(KeymapScreen(focused))

    async def open_command_palette(self) -> None:
        self.action_command_palette()

    async def open_message_search(self) -> None:
        self.push_screen(MessageSearchScreen())

    @property
    def welcome_hints(self) -> str:
        """Textual welcome hint line: keyboard shortcuts.
        Content preserved from `WelcomeScreen.HINTS` at
        `src/toad/screens/welcome.py:242`; moved onto the app so Qt's
        welcome can read the same contract via `self.app.welcome_hints`
        and supply its own gesture string."""
        return (
            "[b]n[/b] new session   [b]ctrl+g[/b] channel view   [b]ctrl+b[/b] sidebar\n"
            "[b]↑ ↓[/b] choose   [b]enter[/b] open"
        )

    def ensure_settings_file(self) -> None:
        settings = self.saved_settings
        path = settings.path()
        if not path.exists():
            settings.save_sync(force=True)
            if path.is_file():
                self.notify(f"Wrote default settings to {path}", title="Settings")

    def publish_clipboard(self, text: str) -> None:
        self.clipboard_transport = self.clipboard_transport.publish(self, text)


    @on(Notify)
    def on_notify(self, event: Notify) -> None:
        self.input_attention.notification(event.notification)

    def get_loading_widget(self) -> Widget:
        return ToadLoadingIndicator()

    def make_opening_view(self, request, origin, identity):
        """Textual's thread-navigation opening view: a `MainScreen` in opening state.
        Imported here (not at module top, not from `ThreadOpening`) so Qt's
        `ThreadOpening.__init__` never has to reach `toad.screens.main` and the
        Textual-widget pyramid it imports (textual_colours, watchdog, ...)."""
        return MainScreen.opening(request, origin, self)

    def thread_view(self, prepared):
        return MainScreen.from_thread(prepared.project, prepared.root,
                                      prepared.thread.incarnation, self.agent_binding,
                                      settings_context=prepared.settings_context)

    def replace_opening_view(self, opening_view, prepared, identity):
        """Textual's `MainScreen` handles both opening and bound lifecycle phases on
        the same instance — `prepared.bind(view)` updates state in place, no swap
        needed. Return the opening_view unchanged so `ThreadOpening.mount` keeps
        driving the same widget. Qt's override is the one that does the real
        swap: see `QtToadApp.replace_opening_view`."""
        return opening_view

    def _handle_exception(self, error: Exception) -> bool:
        """The mounted application owns escaped handler and worker errors."""
        if not self.screen_stack or not self.screen.is_mounted:
            return super()._handle_exception(error)
        self.show_error(error, type(error).__name__)
        return True

    @on(events.Load)
    async def on_load(self) -> None:
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, self.exit)
        asyncio.get_running_loop().add_signal_handler(signal.SIGUSR1, self.relaunch)
        self._prewarm_conversation_css()
        self._prewarm_core_modules()
        db = await self.get_db()
        await db.create()
        self.ensure_settings_file()
        self.colours.start()
        self.saved_settings.apply_all()

    def _prewarm_conversation_css(self) -> None:
        """Load known conversation classes' default CSS in one parse.

        The classes are discovered through their ordinary inheritance rather
        than maintaining a manual list of every channel, tool and Markdown
        component. Registration deduplicates identical sources when widgets
        eventually mount, avoiding a full CSS rebuild of already-open tabs.
        """
        started = monotonic()
        source_count = len(self.stylesheet.source)
        pending = [Widget]
        seen: set[type[Widget]] = set()
        markdown_blocks = set(Markdown.BLOCKS.values())
        while pending:
            owner = pending.pop()
            for widget_type in owner.__subclasses__():
                if widget_type in seen:
                    continue
                seen.add(widget_type)
                pending.append(widget_type)
                if not (widget_type.__module__.startswith("toad.")
                        or widget_type in markdown_blocks or widget_type is KeyGroup) or isabstract(widget_type):
                    continue
                for read_from, css, tie_breaker, scope in widget_type._get_default_css(
                    object.__new__(widget_type)
                ):
                    self.stylesheet.add_source(css, read_from=read_from,
                                               is_default_css=True, tie_breaker=tie_breaker,
                                               scope=scope)
        self.stylesheet.parse()
        if root := os.environ.get("TOAD_PERF_INSTANCE"):
            (Path(root) / "css-prewarm.json").write_text(json.dumps({
                "sources_added": len(self.stylesheet.source) - source_count,
                "duration_ms": (monotonic() - started) * 1000,
            }))


    async def prepare_session(self, mode: str) -> SessionScope:
        """Mount an owner shell under the same admission as visible transitions."""
        async with self._mode_switch_lock:
            return await self.workspace_sessions.prepare(mode)

    def select_session(self, mode: str) -> AwaitComplete:
        """A person's selection: its visit is recorded once the tab is shown."""
        return self._switch(mode, self.tab_order.record_visit)

    def show_history_step(self, mode: str) -> AwaitComplete:
        """A history step: TabOrder recorded its visit when the step was taken."""
        return self._switch(mode, lambda identity: None)

    def _switch(self, mode: str, visited: Callable[[TabIdentity], object]) -> AwaitComplete:
        if mode != self.selected_mode:
            self.navigation_reader.invalidate()
        return AwaitComplete(self._switch_mode_ready(mode, visited))

    async def _switch_mode_ready(self, mode: str, visited: Callable[[TabIdentity], object]) -> None:
        async with self._mode_switch_lock:
            previous = self.selected_mode
            # Source retirement and native preparation may await I/O,
            # child pumps or compensated layout. Their original owners
            # fence those mutations; holding a global paint batch here
            # also withholds the frames those operations may need.
            if self.current_mode != "workspace":
                await super().switch_mode("workspace")
            # A switch is several frames of work: hold the workspace's
            # frames and let the loop run due input and timers between steps, so input is
            # never held behind the whole switch and no half-switched
            # scene is written. Layout still runs for steps that measure.
            # Releasing the hold repaints the screen it held, however the switch ends.
            with self.workspace_screen.hold_frames():
                await self.workspace_sessions.select(mode)
                await self.workspace_screen.prepare_navigation()
                await self.workspace_screen.layout_navigation()
            if mode != previous:
                if entry := self.session_navigation.get(mode):
                    visited(entry.identity)
                self.events.publish(core_events.SessionSelected(mode, previous))


    @cached_property
    def workspace_chrome(self):
        return WorkspaceChrome(self)

    @cached_property
    def workspace_sessions(self):
        return WorkspaceSessions(self)

    @property
    def workspace_screen(self):
        return self.get_screen_stack("workspace")[0]

    @property
    def selected_session(self):
        return self.workspace_sessions.source.view

    def capture_command_origin(self) -> ScreenCommandOrigin:
        return ScreenCommandOrigin(self.screen)

    def open_channel_sort(self, channel: str) -> None:
        group = self.workspace_chrome.channels.roster.groups[channel]
        self.run_worker(group.sort_choice.open_sort(), group="sort-order")

    async def reveal_sidebar(self) -> bool:
        sidebar = self.screen.query_one_optional(CommsSidebar)
        if sidebar is None:
            return False
        sidebar.query_ancestor(SideBar).reveal()
        sidebar.query_ancestor(SideBarCollapsible).collapsed = False
        await sidebar.navigation.focus_current()
        return True

    def workspace_takes_keys(self) -> bool:
        """Only the workspace screen, in idle modal command entry, gives bare keys to the workspace."""
        return (self.current_mode == "workspace" and self.screen is self.workspace_screen
                and self.screen.allows_application_commands)

    @property
    def selected_mode(self):
        return (self.workspace_sessions.source.identity
                if self.current_mode == "workspace" else self.current_mode)

    @property
    def running_loop(self) -> asyncio.AbstractEventLoop:
        loop = self._loop
        if loop is None:
            raise RuntimeError("App is not running")
        return loop

    @on(events.Mount)
    async def on_mount(self) -> None:
        # The terminal driver is running now, so ANSI themes can query its colours.
        await self.colours.mount()
        self.start_client()
        report_broken_keymap(self)

    @on(events.TextSelected)
    async def on_text_selected(self) -> None:
        if self.settings.ui.auto_copy:
            if selection := self.screen.get_selected_text():
                self.copy_to_clipboard(selection)
                self.notify(
                    "Copied selection to clipboard (see settings)",
                    title="Automatic copy",
                )

    async def dispatch_style_action(self, handler, event, default_namespace) -> bool:
        """A right-click offers the drawn action's menu before the click's own action."""
        if (isinstance(event, events.Click) and event.button == 3
                and await handler.action.secondary(self, default_namespace, event)):
            return True
        return await super().dispatch_style_action(handler, event, default_namespace)

    def _set_mouse_over(self, widget, hover_widget) -> None:
        # Textual normally clears and reapplies the *same* :hover styles on
        # every pointer move, including every step of a text-selection drag.
        # The widget's own layout/class invalidation already refreshes styles;
        # neither hover ownership nor pseudo-classes change here.
        if widget is self.mouse_over and hover_widget is self.hover_over:
            return
        super()._set_mouse_over(widget, hover_widget)


    def show_session_tabs(self, shown: bool) -> None:
        """Textual's tab labels draw the open tabs again on the next sidebar presentation."""
        self.show_sessions = shown

    def follow_wheel_scroll_rows(self) -> None:
        self.scroll_sensitivity_y = self.settings.ui.wheel_scroll_rows

    def follow_theme(self) -> None:
        self.colours.choose(self.settings.ui.theme)

    def follow_key_mode(self) -> None:
        for editor in self.settings_widgets(PromptTextArea):
            editor.apply_keyboard_profile()
        self.refresh_bindings()

    def follow_keymap(self) -> None:
        self.set_keymap(self.settings.ui.keymap.native())

    def follow_line_renderer(self) -> None:
        self.colours.refresh_line_renderer()
        self.theme_changed_signal.publish(self.current_theme)

    @staticmethod
    def save_terminal_failure(error: BaseException) -> None:
        """Keep the terminal failure in the existing diagnostic directory."""
        try:
            path = paths.save_error(error, "Terminal_crash")
        except OSError as log_error:
            print(f"Unable to save terminal traceback: {log_error}", file=sys.stderr)
        else:
            print(f"Terminal traceback saved: {path}", file=sys.stderr)

    def run_terminal(self) -> None:
        """Run in the terminal, saving the failure that ended the run: one that escaped, and
        the one Textual retained, which is saved even when closing the app then raised its own
        error or was interrupted."""
        try:
            self.run()
        except Exception as error:
            self.save_terminal_failure(error)
            raise
        finally:
            if self._exception is not None:
                self.save_terminal_failure(self._exception)
        if self._exception is not None:
            raise SystemExit(self.return_code or 1)
        self.return_value.finish()


# Screens that declare keys but open lazily: loaded with the app, after it (they import from
# it), so the keymap catalog lists their keys before they first open. The catalog reads
# loaded declarations; it walks no package.
from toad.screens import keymap, mcp_decision, permissions, settings  # noqa: E402, F401
from toad.widgets import context_explorer  # noqa: E402, F401
