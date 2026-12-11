"""Bounded route discovery without accessing widgets from a reader thread."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import Generic, TypeVar, cast

from agent_comms.coordination.errors import Refused
from agent_comms.nominal.declared_family import DeclaredFamily
from agent_comms.registry.registry_document import RegistrySnapshot
from agent_comms.registry.agent_settings_wire import SettingsScopeContext
from agent_comms.registry.thread_presentation import ExistingSessionLoadPlan
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.registry.threads import ConversationPreparation, Thread
from agent_comms.projects.checkouts import Checkout

from toad.client.agent_processes import AgentProcesses
from toad.client.conversation import CommsViewKey
from toad.client.referenced_core import LIVE_REGISTRY_READ, RegistryRead
from toad.navigation_target import HistoryRouted
from toad.owner_preparation import ExistingOwnerPlan
from toad.client.tab_identity import SessionTabIdentity
from toad.client.connection import Observing

ResultT = TypeVar("ResultT")


@dataclass(frozen=True)
class NavigationRequest(ABC, Generic[ResultT]):
    observed: Observing
    settings_context: SettingsScopeContext = field(default_factory=SettingsScopeContext.global_only, kw_only=True)

    async def prepare(self) -> None:
        """Acquire the complete scope cut before constructing any configured view."""
        (await self.observed.access.current_sidebar()).require_snapshot()

    @abstractmethod
    def read(self) -> ResultT:
        """Resolve authoritative metadata on a reader thread."""


@dataclass(frozen=True)
class CommsNavigation:
    key: CommsViewKey
    viewer: str
    participants: tuple[ThreadIncarnation, ...]
    settings_context: SettingsScopeContext = field(default_factory=SettingsScopeContext.global_only, kw_only=True)


@dataclass(frozen=True)
class CommsNavigationRequest(NavigationRequest[CommsNavigation]):
    project_path: Checkout
    route: HistoryRouted

    def read(self) -> CommsNavigation:
        """The owner reads the conversation as the one human sender this UI speaks as."""
        resolved = self.route.prepare(self.observed, self.observed.user_identity(self.project_path).name)
        return CommsNavigation(
            CommsViewKey(str(self.observed.root), resolved.conversation),
            resolved.viewer,
            resolved.participants,
            settings_context=self.settings_context,
        )


@dataclass(frozen=True)
class OpenThread:
    mode: str
    root: str
    name: str


@dataclass(frozen=True)
class ThreadScope:
    """One thread in one observed bus root and project checkout."""

    root: str
    thread: Thread
    project: Checkout
    settings_context: SettingsScopeContext = field(default_factory=SettingsScopeContext.global_only, kw_only=True)


@dataclass(frozen=True)
class ThreadNavigation(ThreadScope, DeclaredFamily, affix="ThreadNavigation"):

    async def open(self, opening: ThreadOpening) -> str:
        return await opening.navigator.mount(self, opening)

    def bind(self, screen) -> None:
        """A saved conversation does not authorize starting its stopped owner."""
        screen.use_mailbox()

    def launch_screen(self, app):
        """A named launch (a restored tab, a resumed session) retains the same acquired
        identity as a sidebar open; the frontend draws the thread's view."""
        screen = app.thread_view(self)
        self.bind(screen)
        return screen


class ExternalThreadNavigation(ThreadNavigation):
    def bind(self, screen) -> None:
        super().bind(screen)
        screen.apply_external_mailbox_sources()


@dataclass(frozen=True)
class NativeThreadNavigation(ThreadNavigation):
    plan: ExistingSessionLoadPlan

    def bind(self, screen) -> None:
        screen.apply_native_load_plan(self.plan)


@dataclass(frozen=True)
class ExistingThreadNavigation(ThreadNavigation):
    existing: OpenThread

    async def open(self, opening: ThreadOpening) -> str:
        navigator = opening.navigator
        source = navigator.app.session_navigation.source(self.existing.mode)
        if source is not None:
            if (source.coordination_root, source.thread_identity.thread_name()) == (
                self.existing.root,
                self.existing.name,
            ):
                source.select_settings_parent(self.settings_context)
                await navigator.app.session_navigation.close_many((opening.view.id,))
                await navigator.app.select_session(self.existing.mode)
        # An obsolete open-view identity must never manufacture a duplicate.
        return navigator.app.selected_mode


@dataclass(frozen=True)
class ThreadNavigationRequest(NavigationRequest[ThreadNavigation]):
    """Open a thread from what the observed Core answers: its root and its registry."""

    target: str
    project: Checkout
    open_threads: tuple[OpenThread, ...]
    registry_read: RegistryRead = LIVE_REGISTRY_READ

    @property
    def root(self) -> str:
        return str(self.observed.root)

    def read(self) -> ThreadNavigation:
        names = (self.target, *(view.name for view in self.open_threads if view.root == self.root))
        snapshot = self.registry_read.snapshot(self.observed, names)
        return replace(self.read_from(snapshot), settings_context=self.settings_context)

    def read_from(self, snapshot: RegistrySnapshot) -> ThreadNavigation:
        thread = snapshot.require(self.target)
        project = thread.worktree
        existing = next(
            (
                view
                for view in self.open_threads
                if view.root == self.root
                and snapshot.canonical_name(view.name) == thread.name
            ),
            None,
        )
        if existing is not None:
            return ExistingThreadNavigation(self.root, thread, project, existing)
        return thread.prepare_conversation(ThreadConversationPreparation(
            self.root, thread, project, snapshot, self.observed.agent_processes))


@dataclass(frozen=True)
class ThreadConversationPreparation(ThreadScope, ConversationPreparation):
    snapshot: RegistrySnapshot
    agents: AgentProcesses

    def external(self) -> ThreadNavigation:
        return ExternalThreadNavigation(self.root, self.thread, self.project)

    def native(self) -> ThreadNavigation:
        """A native thread's view holds its agent's session where this client starts agents.
        Through a connection that starts none (a UI profile: the phone, a remote terminal) it
        can hold no session, so its input reaches the thread as an external thread's does,
        through Core's inbox. Bound as a session it kept the agent's sources with no agent,
        and every send to a live thread came back "No agent is connected to this tab"
        (Tristan, Pixel 8a, 2026-11-20)."""
        return self.agents.start(self.session, lambda _reason: self.external())

    def session(self) -> ThreadNavigation:
        binding = self.thread.owner_binding(self.snapshot)
        plan = ExistingOwnerPlan.from_binding(binding)
        if not plan.available:
            return ThreadNavigation(self.root, self.thread, self.project)
        return NativeThreadNavigation(
            self.root, self.thread, self.project, plan.require_plan()
        )


class ThreadOpening:
    """The actual unfinished task owns completion and survives one waiter."""

    def __init__(
        self,
        navigator,
        owner_mode: str,
        request: ThreadNavigationRequest,
        origin,
        identity: SessionTabIdentity,
    ) -> None:
        self.navigator, self.owner_mode = navigator, owner_mode
        self.request, self.origin = request, origin
        self.identity = identity
        # Polymorphic opening-view factory on `NavigationHost`. Textual returns
        # `MainScreen.opening(...)`; Qt returns `QtOpeningSessionView(...)`.
        # Removing the direct `from toad.screens.main import MainScreen` lazy
        # import cuts Qt free of the entire Textual-widget pyramid
        # (session_presentation → widgets.conversation → widgets.prompt →
        # widgets.inline_message → textual_colours → watchdog/ncurses/pathspec).
        self.view = navigator.app.make_opening_view(request, origin, identity)
        self.task = asyncio.create_task(self.run(), name="thread-navigation")

    @property
    def key(self) -> tuple[str, str, str]:
        return self.owner_mode, self.request.root, self.request.target

    async def run(self) -> str:

        navigator = self.navigator
        try:
            await navigator.mount_loading(self)
            prepared = await navigator.app.navigation_reader.read(self.request)
            if prepared is None:
                await navigator.app.session_navigation.close_many((self.view.id,))
                return navigator.app.selected_mode
            if (
                navigator.app.workspace_sessions.views.get(self.view.id)
                is not self.view
            ):
                return navigator.app.selected_mode
            if not await navigator.app.preparation.run_thread(
                lambda: navigator.app.coordination_access.current(self.request.root)
            ):
                raise RuntimeError("The thread's bus route changed while opening")
            return await prepared.open(self)
        except Refused as error:
            self.view.opening_failed(error)
            return navigator.app.selected_mode
        finally:
            navigator.finished(self)


class NavigationReader:
    """Latest intent wins; at most two real metadata reads run concurrently.

    A cancelled UI waiter cannot free the work slot of a thread still
    waiting on a filesystem/core lock. Superseded queued requests never read.
    """

    def __init__(self) -> None:
        self._slots = asyncio.Semaphore(2)
        self._pending: set[asyncio.Task[object]] = set()
        self._generation = 0
        self._closed = False

    def invalidate(self) -> None:
        self._generation += 1

    async def read(self, request: NavigationRequest[ResultT]) -> ResultT | None:
        if self._closed:
            return None
        self.invalidate()
        generation = self._generation
        await request.prepare()
        await self._slots.acquire()
        if self._closed or generation != self._generation:
            self._slots.release()
            return None
        try:
            pending = asyncio.create_task(
                asyncio.to_thread(request.read), name="navigation-read"
            )
        except BaseException:
            self._slots.release()
            raise
        tracked = cast(asyncio.Task[object], pending)
        self._pending.add(tracked)
        tracked.add_done_callback(self._finished)
        await asyncio.wait((pending,))
        if self._closed or generation != self._generation:
            return None
        return pending.result()

    def _finished(self, task: asyncio.Task[object]) -> None:
        self._pending.discard(task)
        if not task.cancelled():
            task.exception()
        self._slots.release()

    async def aclose(self) -> None:
        self._closed = True
        self.invalidate()
        if self._pending:
            await asyncio.gather(*tuple(self._pending), return_exceptions=True)
