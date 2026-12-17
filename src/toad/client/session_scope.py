"""Shared session scope: the logical answers every session view provides.

Native sessions compose this with their framework base (ToadNode for Textual,
QWidget for Qt). The shared contract owns identity, display, navigation and
source answers without importing any toolkit.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import Never

from agent_comms.errors import RelationViolationError
from agent_comms.nominal.field_codec import AcpSessionId
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.agent_settings_wire import AgentSettingsScope, GlobalSettingsScope, SettingsScopeContext
from metaclass_registry import AbstractHooksMeta

from toad.client.bus_identity import WireScoped
from toad.client.host import CommsHost
from toad.launch_binding import AgentBinding
from toad.agent_binding import AgentConnection, NoAgentConnection
from toad.client.category_selection import CategorySelection, NoCategorySelection
from toad.navigation_target import NavigationTarget, NoTarget, ThreadTarget
from toad.project_path_owner import CheckoutRoot
from toad.thread_identity import NoThreadIdentity, SessionIdentity, ThreadIdentity
from toad.transcript_scope import NoTranscript, TranscriptScope
from toad.navigation_context import NavigationContext
from toad.navigation_context import NavigationDestination
from toad.navigation_context import NavigationOwner
from toad.constants import WELCOME


class SessionOrigin(metaclass=AbstractHooksMeta):
    """An origin answers for itself, including when its view is unavailable."""

    @abstractmethod
    def transcript_scope(self) -> TranscriptScope: ...

    @abstractmethod
    def require(self) -> ProjectOrigin: ...


class NoSessionOrigin(SessionOrigin):
    def __init__(self, view: str = "unavailable view") -> None:
        self.view = view

    def transcript_scope(self) -> NoTranscript:
        return NoTranscript()

    def require(self) -> Never:
        raise RelationViolationError(f"View {self.view!r} has no session origin")


class SessionScope(WireScoped):
    """The logical session: identity, display name, navigation and source.

    A plain parent: ABCMeta would conflict with each toolkit's widget metaclass.

    Native subclasses add their framework base. Textual adds ToadNode,
    COMMANDS, sidebars, keyboard_scopes and _pre_process. Qt adds its
    QWidget and native lifecycle.
    """

    settings_parent_context: SettingsScopeContext = SettingsScopeContext.global_only()
    """The selected settings ancestry retained before this view's first read."""

    def view_settings_entries(self, contents) -> tuple:
        """A view without a settings read graph supplies no view-settings editor."""
        return ()

    def session_settings_entries(self, contents) -> tuple:
        """The settings-pane entry for this view's agent session, as ``contents`` (a thread
        sidebar) draws it: none unless the view is bound to an agent session's sources
        (`BoundSources`). Textual's `ViewSettingsScope` answers the same for its views."""
        return ()

    @property
    def is_current(self) -> bool:
        raise NotImplementedError

    @property
    def display_name(self) -> str:
        raise NotImplementedError

    @property
    def navigation_target(self) -> NavigationTarget:
        """The destination this view shows, or ``NoTarget()`` when it has none (e.g. Welcome)."""
        return NoTarget()

    @property
    def origin(self) -> SessionOrigin:
        """Views without a session cannot serve as the source of a thread opening."""
        return NoSessionOrigin(self.mode)

    def view_project(self) -> Checkout | None:
        """The checkout this view belongs to, or ``None`` when the view has none of its own."""
        return None

    @property
    def operational_binding(self):
        """The agent this session runs: a view with no agent (welcome, a channel, a CLI
        inbox) has none. Textual's `MainScreen` answers its presentation's binding, Qt's
        conversation views their `agent_binding`."""
        return NoAgentConnection()

    @property
    def category_selection(self) -> CategorySelection:
        """The categories this view's transcript shows. A view without a transcript filters
        nothing; a view that filters inherits `CategorySelection`, which answers itself."""
        return NoCategorySelection()

    _identity: SessionIdentity = NoThreadIdentity()

    @property
    def thread_identity(self) -> SessionIdentity:
        """Default for a view that has no thread (welcome, home). Views holding a
        thread bind `_identity` (or override this property)."""
        return self._identity

    @property
    def coordination_root(self) -> str | None:
        """The bus root this session's thread is read from; a view with no thread has none.
        Thread navigation asks every open session for it to find a tab already showing a
        thread, so every frontend's views answer it the same way."""
        return self.thread_identity.wire_root()

    @property
    def sidebar_thread_identity(self) -> SessionIdentity:
        return self.thread_identity

    @property
    def sidebar_relationship_identity(self):
        return self.sidebar_thread_identity

    def close_configuration(self) -> None:
        """A view without its own settings holds no configuration to close."""

    def configuration_actions(self) -> tuple:
        """A view without a configurable subject offers no configuration operations."""
        return ()

    def settings_target(self) -> tuple[AgentSettingsScope, str]:
        """This view's settings scope and the channel a thread scope sits under: a view with
        no subject (the welcome, an opening view) shows the global settings."""
        return (GlobalSettingsScope(), "")

    def select_settings_parent(self, context: SettingsScopeContext) -> None:
        """Retain the selected ancestry; configured views also replace their read graph."""
        self.settings_parent_context = context

    async def view_menu_entries(self) -> tuple:
        """A view without a subject supplies no subject actions; the workspace adds navigation."""
        return ()

    @property
    def bound_agent(self) -> AgentConnection:
        """The agent this view presents. A view with none (the welcome, a DM's
        `ConversationView`) answers `NoAgentConnection`, which has no plan and whose events
        never fire, so a panel reads the agent without testing for its absence. A view that
        binds an agent (`AgentBoundConversation`) overrides this with its binding."""
        return NoAgentConnection()

    def matches_launch(self, agent_identity: str, session_id: AcpSessionId) -> bool:
        return False

    def apply_external_mailbox_sources(self) -> None:
        """`ExternalThreadNavigation.bind` calls this on the view it opens. A view that
        presents a conversation (`BoundSources`) takes its mailbox sources; a view with no
        sources (the welcome, an opening view) has none to change."""

    def apply_native_load_plan(self, plan) -> None:
        """`NativeThreadNavigation.bind` calls this on the view it opens. A view that presents
        a conversation (`BoundSources`) gives its sources the plan; a view with none keeps
        nothing."""

    async def wait_content_ready(self) -> None:
        """Opening a tab returns once its content has loaded. A view composed with its
        content, or one that draws it as it arrives, is ready once shown; a view that loads
        first waits here."""

    def close_core_events(self) -> None:
        """End the view's Core subscriptions before its tab entry is forgotten. A view with
        no Core subscriptions has nothing to close."""

    async def retire_presentation(self) -> None:
        """Let go of what the view drew before the tab it returns to is shown. A view that
        keeps nothing beside the rows it shows has nothing to let go of."""


class ProjectOrigin(SessionOrigin, SessionScope):
    """Home and thread views can open a thread from their own project and identity."""

    project_path: Checkout
    is_attached: bool

    @property
    def origin(self) -> SessionOrigin:
        return self

    def view_project(self) -> Checkout:
        return self.project_path

    def transcript_scope(self) -> TranscriptScope:
        return self.thread_identity.transcript_scope()

    def require(self) -> ProjectOrigin:
        return self

    def agent_for_opening(self, default: AgentBinding) -> AgentBinding:
        """A project origin with no launch of its own opens views with the app's binding."""
        return default

    def opening_standing(self, selected_mode: str) -> str:
        """A tab switch invalidates an opening requested from a thread view."""
        return selected_mode


class ThreadViewNavigation(ProjectOrigin):
    """A view showing one thread navigates as that thread: its target is the thread, and
    what it opens attaches to the view's own tab, in its project, acting as the thread.
    Textual's `MainScreen` and Qt's `QtThreadView` both inherit this, so a thread's
    configuration actions (model, thinking level, service tier) reach both."""

    @property
    @abstractmethod
    def navigation_mode(self) -> str:
        """The tab this view is."""

    @property
    def navigation_target(self):
        return self.thread_identity.navigation_target(ThreadTarget, NoTarget)

    @property
    def navigation_context(self) -> NavigationContext:
        return NavigationContext(self.app, self.navigation_mode, self.project_path,
                                 self.thread_identity.thread_name(),
                                 settings_context=self.navigation_target.settings_context(self))


class HomeSessionOrigin(NavigationOwner, ProjectOrigin, CheckoutRoot):
    """Home, the welcome: every row and link opens from here whichever tab is shown
    (`TargetOpen`), so another tab being selected meanwhile, as a second tap's opening is,
    leaves its openings current. Textual's `WelcomeScreen` and Qt's `QtWelcomeOrigin`.

    Home acts as the reader, whose thread is the bus's user thread: a read of Core's whole
    registry, which over a remote connection is megabytes and seconds. It is read once, off
    the loop, before a target opens from here (`prepare_history_origin`), and kept; every
    answer after that (`navigation_context`, `ThreadOrigin.capture` and its re-check when
    the opening ends) reads the kept one. Qt's origin computed it on every read, on the GUI
    thread: opening a thread from the welcome held the loop for a registry read, twice
    (2026-11-22, a sampled stack of a long loop step)."""

    app: CommsHost

    def read_history_identity(self, project) -> ThreadIdentity:
        """The reader's own thread on the bus observed now; blocks, so it runs on a worker."""
        observed = self.app.coordination_access.observation.observed()
        return ThreadIdentity(observed.user_identity(project).incarnation, str(observed.root))

    async def prepare_history_origin(self) -> None:
        identity = await self.app.preparation.run_thread(self.read_history_identity, self.project_path)
        self.home_identity_read(identity)

    def home_identity_read(self, identity: SessionIdentity) -> None:
        """The reader's thread was read: it is home's identity."""
        self._identity = identity

    def opening_standing(self, selected_mode: str) -> str:
        return ""

    @property
    def navigation_context(self) -> NavigationContext:
        return NavigationContext(self.app, WELCOME, self.project_path, self.thread_identity.thread_name())

    async def open_sidebar_target(self, target: NavigationDestination) -> None:
        """Home reads who the reader is, off the loop, before it opens anything
        (`HomeSessionOrigin.prepare_history_origin`, which every class of this family also
        inherits: Textual's `WelcomeScreen` wrote this and Qt's origin did not, and read the
        identity on the GUI thread instead)."""
        await self.prepare_history_origin()
        await super().open_sidebar_target(target)


class NoConversationView(SessionScope):
    """The view the thread sidebar follows while no conversation is open: the welcome, as
    Textual's welcome is a `SessionScope` answering the defaults. Every answer a panel reads
    is this family's own absent member (`NoThreadIdentity`, `NoCategorySelection`,
    `NoAgentConnection`), so a binder takes a view and never tests for one."""

    @property
    def is_current(self) -> bool:
        return False
