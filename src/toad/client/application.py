"""The client application every native frontend composes: Core events, the launch's agent
binding and lifetime, session and thread navigation, thread actions, the sidebar's state,
the tab order and its tracker, and the coordination access over the launch's connection.

A native application inherits this beside its toolkit's application class, calls
initialize_client once from its own constructor, and answers show_history_step with its
own view switch. Changing bus switches the connection under these owners; none of them is
built again (switch_bus).
"""

from __future__ import annotations

import sys
import asyncio
import json
import time
from abc import abstractmethod
from collections.abc import Awaitable, Iterable
from functools import cached_property, partial
from pathlib import Path
from typing import ClassVar

from agent_comms.messaging.display_order import ThreadSort
from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId
from agent_comms.registry.agent_settings_wire import ChannelSettingsScope
from agent_comms.registry.roster_visibility import RosterVisibility
from agent_comms.transport.held_ui_profiles import HeldUiProfiles
from agent_comms.transport.tailnet_buses import PeerBus
from agent_comms.transport.tailnet_profiles import AskedPeer, HoldingPeerProfile, TailnetProfiles
from agent_comms.transport.tools.tailnet import CommsTailnetBusesTool, CommsTailnetProfileTool
from toad.client.application_settings import ApplicationSettings
from toad.neovim_hosting import HostsNeovim
from toad.settings_schema import SETTINGS
from toad.sidebar_arrangement import SidebarLayout

from formbridge.operations import OperationKind

from toad.client.pending import BusConnecting, ExclusiveOperation, awaited
from toad.application_lifetime import ApplicationLifetime, ApplicationStart
from toad.core.link_context_changed import CoreEventStream
from toad.heap import HEAP
from toad.client import bus_connect
from toad.client.bus_selection import (
    BusChoice,
    BusesFound,
    BusPickerHost,
    HeldBus,
    TailnetAnswer,
    TailnetUnanswered,
    as_openable_profile,
)
from toad.client.agent_processes import AgentProcesses
from toad.client.connection import CoreConnection
from toad.client.db import DB
from toad.client.input_attention import InputAttention
from toad.client.resource_release import AsyncResourceRelease
from toad.client.session_tracker import OpenTab, SessionTracker, SidebarState
from toad.client.tab_order import TabOrder
from toad.constants import WELCOME
from toad.core import session_requests
from toad.launch_binding import AgentBinding
from toad.launch_opening import LaunchOpening, NoLaunchOpening
from toad.navigation_preparation import NavigationReader
from toad.render_backend import PreparedRenderer
from toad.session_host import NavigationHost
from toad.session_navigation import SessionNavigation
from toad.preferences import SavedSettings
from toad.setting_declarations import Effect
from toad.sourced_state import SourcedState
from toad.terminal_origin import TerminalOrigin
from toad.thread_actions import ThreadActions
from dataclasses import dataclass
from agent_comms.errors import RelationViolationError
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.agent_settings_wire import SettingsScopeContext
from toad.navigation_target import ThreadTarget
from toad.client.session_scope import HomeSessionOrigin
from toad.client.tab_identity.kinds import MailboxTab
from toad.navigation_preparation import (
    OpenThread,
    ThreadNavigation,
    ThreadNavigationRequest,
    ThreadOpening,
)
from toad.session_host import HostedThreadOrigin



@dataclass(frozen=True)
class ThreadOrigin(HostedThreadOrigin):
    source: HomeSessionOrigin
    standing: str
    root: str | None
    identity: str

    @classmethod
    def capture(cls, app: NavigationHost, source: HomeSessionOrigin) -> ThreadOrigin:
        return cls(
            source,
            source.opening_standing(app.selected_mode),
            source.coordination_root,
            source.thread_identity.thread_name(),
        )

    def current(self, navigator: ThreadNavigator, owner_mode: str) -> bool:
        app = navigator.app
        if app.application_running and self.source.is_attached:
            if app.workspace_sessions.origin(owner_mode) is self.source:
                return self == self.capture(app, self.source)
        return False

class ThreadNavigator:
    def __init__(self, app: NavigationHost) -> None:
        self.app = app
        self.pending: dict[tuple[str, str, str], ThreadOpening] = {}

    async def open_named(self, *, owner_mode: str, project_path: Checkout, name: str,
                         settings_context: SettingsScopeContext) -> str:
        """A thread known only by name (a command's result, a label): Core answers its birth."""
        return await self.open(owner_mode=owner_mode, project_path=project_path, target=ThreadTarget(name),
                               settings_context=settings_context)

    async def open(self, *, owner_mode: str, project_path: Checkout, target: ThreadTarget,
                   settings_context: SettingsScopeContext = SettingsScopeContext.global_only()) -> str:
        app = self.app
        try:
            source = app.workspace_sessions.origin(owner_mode).require()
        except RelationViolationError as error:
            app.show_error(error, f"Cannot open thread from {owner_mode!r}")
            return app.selected_mode
        origin = ThreadOrigin.capture(app, source)
        access = app.coordination_access
        observed = await app.preparation.run_thread(access.observation.observed)
        requested_root = str(observed.root)
        if not origin.current(self, owner_mode):
            app.show_warning(
                f"Thread origin for {owner_mode!r} is no longer current; row ignored.",
                "Thread navigation",
            )
            return app.selected_mode
        mounted_root = str(Path(requested_root).expanduser())
        open_threads = []
        for details in app.session_tracker.ordered_sessions:
            view = app.session_navigation.source(details.mode_name)
            if view is None:
                continue
            root, name = view.coordination_root, view.thread_identity.thread_name()
            if (root, name) == (mounted_root, target.name):
                view.select_settings_parent(settings_context)
                await app.select_session(details.mode_name)
                return details.mode_name
            if root is not None:
                open_threads.append(OpenThread(details.mode_name, root, name))
        same_root_names = tuple(view.name for view in open_threads if view.root == requested_root)
        incarnation, registry_read = await target.incarnation_in(app.preparation, observed, same_root_names)
        identity = MailboxTab(incarnation, requested_root)
        request = ThreadNavigationRequest(
            observed, target.name, project_path, tuple(open_threads), registry_read=registry_read,
            settings_context=settings_context,
        )
        key = owner_mode, request.root, request.target
        if pending := self.pending.get(key):
            return await asyncio.shield(pending.task)
        opening = ThreadOpening(self, owner_mode, request, origin, identity)
        self.pending[key] = opening
        return await asyncio.shield(opening.task)

    def finished(self, opening: ThreadOpening) -> None:
        if self.pending.get(opening.key) is opening:
            del self.pending[opening.key]

    async def close(self) -> None:
        tasks = tuple(opening.task for opening in self.pending.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def mount_loading(self, opening: ThreadOpening) -> None:
        await self.app.session_navigation.new(
            opening.identity, lambda: opening.view, title=opening.request.target
        )

    async def mount(self, prepared: ThreadNavigation, opening: ThreadOpening) -> str:
        # Polymorphic opening→bound lifecycle swap. Textual's MainScreen handles
        # both phases on the same instance so this is a no-op (returns opening.view).
        # Qt constructs a `QtMailboxView` from the prepared tuple and swaps it into
        # `QtWorkspaceViews.pages`+`.views` at the opening view's mode slot, so the
        # remaining `prepared.bind(view)` + `bind_opened` + `_prepare_content` +
        # `wait_content_ready` calls drive the bound-state view rather than the
        # opening placeholder. Before this hook Qt left the placeholder mounted
        # forever ("Opening …" visible until the tab was closed).
        view = self.app.replace_opening_view(opening.view, prepared, opening.identity)
        prepared.bind(view)
        self.app.session_navigation.bind_opened(
            view,
            original=(prepared.root, prepared.thread.incarnation),
            name=prepared.thread.name,
            project=prepared.project,
        )
        await view._prepare_content()
        await view.wait_content_ready()
        return (
            view.id
            if self.app.workspace_sessions.views.get(view.id) is view
            else self.app.selected_mode
        )

class SettingsKept(ExclusiveOperation):
    """Writes the settings in use to their file after a change meant to outlive the run;
    a newer change's write replaces one still running."""


class SidebarExpansionKept(ExclusiveOperation):
    """Writes sidebar tree expansion state to ToadDatabase off the UI thread;
    a newer toggle coalesces into one snapshot write."""


@awaited(BusConnecting)
class BusSwitch(OperationKind):
    """Switches the application onto a bus the reader chose."""


class PeerProfileRequest(ExclusiveOperation):
    """Asks a tailnet peer for a profile to its bus; a newer ask replaces it."""


class BusDiscovery(ExclusiveOperation):
    """Asks the tailnet which peers hold a bus; a newer ask, a picker the reader just
    opened, replaces the one running."""


class ApplicationPresence:
    """Whether an application window is active, unfocused, or suspended/hidden in the background.

    Returning from suspension (Android Doze, app switch, or network switch while hidden)
    must reset retry backoff, recycle kept HTTP sockets and replace a possibly half-open
    observation (`CoordinationAccess.resume`); returning from focus loss only clears
    backoff if currently failed (`CoordinationAccess.focus_returned`)."""

    def activate(self, app: ClientApplication) -> ApplicationPresence:
        return ACTIVE_PRESENCE

    def deactivate(self, app: ClientApplication) -> ApplicationPresence:
        app.application.backgrounded()
        return INACTIVE_PRESENCE

    def suspend(self, app: ClientApplication) -> ApplicationPresence:
        app.application.backgrounded()
        app.set_animations_paused(True)
        return SUSPENDED_PRESENCE


class ActivePresence(ApplicationPresence):
    pass


class InactivePresence(ApplicationPresence):
    def activate(self, app: ClientApplication) -> ApplicationPresence:
        app.coordination_access.focus_returned()
        app.workspace_sessions.selected.reload()
        return ACTIVE_PRESENCE


class SuspendedPresence(ApplicationPresence):
    def activate(self, app: ClientApplication) -> ApplicationPresence:
        app.set_animations_paused(False)
        # `resume()` publishes `CoordinationObserved` once the fresh observation attaches,
        # which triggers `stores_changed` -> `selected.reload()` on the new observer instead
        # of racing a synchronous reload against the retiring one (`ObserverRetired`).
        app.coordination_access.resume()
        return ACTIVE_PRESENCE

    def deactivate(self, app: ClientApplication) -> ApplicationPresence:
        # Staying suspended across a transient Inactive tick preserves full socket resume.
        return self


ACTIVE_PRESENCE = ActivePresence()
INACTIVE_PRESENCE = InactivePresence()
SUSPENDED_PRESENCE = SuspendedPresence()


class ClientApplication(BusPickerHost, ApplicationSettings, NavigationHost, HostsNeovim):
    """One launch's client state and its session operations, shared by every frontend."""

    def _prewarm_core_modules(self) -> None:
        self.coordination_access.connection.prewarm()

    input_attention: InputAttention
    """The title that blinks while input is required; each frontend sets its own."""

    @abstractmethod
    def workspace_takes_keys(self) -> bool:
        """Whether a bare key is the workspace's, not a text field's: a tab key (J, K, H, L)
        moves between tabs only then."""

    def history_displayed(self) -> None:
        """A view's history was painted, in either frontend: the process's heap hears it
        (`toad.heap`). Only Textual's app told it until 2026-11-22; Qt's heap was never frozen
        after its startup."""
        HEAP.history_displayed()

    def set_animations_paused(self, paused: bool) -> None:
        """Pause or resume the frontend's animation timer while the app is suspended."""

    def open_settings(self) -> SavedSettings:
        """The settings file every frontend reads at launch and writes on a change; each
        change applies its `Effect` through `apply_setting_effect`, so a setting changed in
        either frontend's settings screen repaints what it reaches at once. A frontend
        applies them all once its widgets exist (`SavedSettings.apply_all`)."""
        path = SavedSettings.path()
        try:
            raw = json.loads(path.read_text("utf-8"))
        except FileNotFoundError:
            raw = {}
        return SavedSettings(raw, applied=self.apply_setting_effect, report_error=self.settings_not_saved)

    def settings_not_saved(self, error: Exception) -> None:
        self.show_error(error, "Settings")

    def apply_setting_effect(self, field) -> None:
        """An app-wide setting changed: its `Effect` repaints the open widgets it reaches,
        each reading through its nearest settings scope (a view's override still wins).

        One setting's effect failing does not stop the others: `SavedSettings.apply_all` runs
        every setting through here as the app starts, and a single raise there would leave the
        app unable to open (2026-11-18: a saved theme Qt could not draw stopped the phone app at
        every launch). The failure is shown and saved by the app's error owner (`show_error`,
        which writes it to logs/errors), titled by the setting, and the setting's value stays."""
        if (effect := field.metadata(Effect)) is None:
            return
        try:
            effect.apply(self, field)
        except Exception as error:
            self.show_error(error, f"Setting {field.path.value}")

    @abstractmethod
    def settings_widgets(self, widget_type: type) -> Iterable:
        """This app's open widgets composing ``widget_type``, a capability a setting's
        `Effect` reaches (`Effect.open_widgets`) to repaint by the changed setting."""

    @abstractmethod
    def follow_wheel_scroll_rows(self) -> None:
        """A mouse wheel notch now scrolls `ui.wheel_scroll_rows` rows."""

    def follow_context_menu(self) -> None:
        """Apply `ui.context_menu` preferences (press-and-hold timing, menu row chrome)."""

    def follow_list_chrome(self) -> None:
        """Apply `ui.list_chrome` preferences (list/tree row dividers, padding, selection rail)."""

    def follow_overlays(self) -> None:
        """Apply `ui.overlays` preferences (scrollbar fade delay, notice cards, tab-switch toast)."""

    def follow_sidebar_chrome(self) -> None:
        """Apply `ui.sidebar_chrome` preferences (sidebar search, header padding, picker density)."""

    def follow_tab_bar(self) -> None:
        """Apply `ui.tab_bar` preferences (tab width cap, min visible tabs, gap, padding)."""

    @abstractmethod
    def follow_theme(self) -> None:
        """Draw everything in the `ui.theme` scheme now named."""

    @abstractmethod
    def follow_key_mode(self) -> None:
        """Every input editor and key binding follows the `ui.key_mode` now chosen."""

    @abstractmethod
    def follow_keymap(self) -> None:
        """Every command answers the keys `ui.keymap` now gives it (its defaults otherwise)."""

    @abstractmethod
    def follow_line_renderer(self) -> None:
        """The `diff` settings changed: lines draw by them from now on, open ones again."""

    def update_show_sessions(self) -> None:
        """The session tabs show as `ui.sessions_bar` says for this many open tabs."""
        self.show_session_tabs(self.settings.ui.sessions_bar.shown(len(self.open_tabs)))

    def set_message_font_scale(self, percent: int) -> int:
        """Set `ui.message_font_scale` within [50, 200] and persist it."""
        updated = max(50, min(200, int(percent)))
        if updated != self.settings.ui.message_font_scale:
            self.saved_settings.set(SETTINGS.ui.message_font_scale, updated)
            self.run_operation(SettingsKept, self.saved_settings.save)
        return updated

    def adjust_message_font_scale(self, delta: int) -> int:
        """Step `ui.message_font_scale` by `delta` percentage points within [50, 200] and save."""
        return self.set_message_font_scale(self.settings.ui.message_font_scale + delta)

    def reset_message_font_scale(self) -> int:
        """Reset `ui.message_font_scale` to 100% and save."""
        return self.set_message_font_scale(100)

    def open_text_size_control(self) -> None:
        """Present a frontend's nested text-size adjuster (overridden by graphical frontends)."""

    @abstractmethod
    def show_session_tabs(self, shown: bool) -> None:
        """Show or hide the session tabs; the open tabs draw with the current unread badge."""

    def roster_visibility(self) -> RosterVisibility:
        """Which threads Core lists for the sidebar: every one the global filters or some
        project's or channel's own show."""
        return self.saved_settings.roster_visibility()

    def channel_settings(self, channel: str) -> SourcedState:
        """``channel``'s own settings: Global -> the channel."""
        return self.saved_settings.scope_settings(
            ChannelSettingsScope(channel).ancestry())

    def _channel_resolved_settings(self, channel: str) -> SourcedState:
        return self.saved_settings.resolved_scope_settings(
            ChannelSettingsScope(channel).ancestry())

    def channel_visibility(self, channel: str) -> RosterVisibility:
        """Which of ``channel``'s threads it lists, by its own filters or those it inherits."""
        return self.saved_settings.visibility(self._channel_resolved_settings(channel))

    def channel_thread_sort(self, channel: str) -> type[ThreadSort]:
        """The thread sort order for ``channel``, resolved through the scope chain."""
        return self.saved_settings.thread_sort_order(self._channel_resolved_settings(channel))

    def _make_render_processes(self):
        """The renderer every frontend submits preparation work to. The default wraps this
        launch's shared `PreparationRuntime`; a frontend whose consumer owns per-thread
        context (Textual's message pump and Worker) overrides this to wrap it so detached
        work never borrows those contexts. Hoisting the attribute here so both frontends
        answer `app.render_processes` the same way, replacing the Qt app that had none and
        the TUI app that set its own (`ToadApp.__init__`, which `WireHistory` and the draft
        renderer already submitted through)."""
        return PreparedRenderer(self.preparation)

    def initialize_client(
        self,
        agent_binding: AgentBinding,
        connection: CoreConnection,
        agent_session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId(),
        opening: LaunchOpening = NoLaunchOpening(),
    ) -> None:
        """The launch's client owners, built once from the native constructor.

        The renderer starts here, before any view asks it to prepare a page: a process pool
        spawned lazily by the first page read held every frontend's first transcript blank
        for its workers' startup (3.7 s on desktop Qt, which never started it). The native
        constructor runs before a terminal captures stderr, which spawn bookkeeping needs."""
        self.preparation.renderer.start()
        self.render_processes = self._make_render_processes()
        self.events = CoreEventStream(self)
        self.navigation_reader = NavigationReader()
        self.agent_binding = agent_binding
        self.application = self.lifetime_kind(self, agent_session_id, opening)
        self.session_navigation = SessionNavigation(self)
        self.thread_navigation = ThreadNavigator(self)
        self.thread_actions = ThreadActions(self)
        db = DB()
        self.sidebar_state = SidebarState(
            expanded=db.read_tree_expanded(TerminalOrigin.of()),
            on_expanded_changed=self._record_sidebar_expanded,
        )
        self.tab_order = TabOrder(
            lambda identity: self.show_history_step(identity.mode_name),
            home=WELCOME,
            db=db,
            scopes=lambda: self.coordination_access.connection.tab_scopes(),
        )
        self._session_tracker = SessionTracker(self.tab_order)
        self._launch_connection = connection
        self.coordination_access = connection.open_access(self)
        # Every frontend acts on the workspace requests published on the navigator.
        self.session_navigation.bind_events()
        # One switch at a time: a second pick waits for the first to finish moving the owners.
        self.bus_switching = asyncio.Lock()

    def offered_buses(self, now: float) -> tuple[BusChoice, ...]:
        """The buses this launch can open (preserved even after switching between local and remote)."""
        return self._launch_connection.offered_buses(now)

    def open_bus(self, choice: BusChoice) -> None:
        """Switch this session onto a bus the reader picked."""
        self.run_operation(BusSwitch, partial(self.switch_bus, choice))

    def _open_held_profile(self, path, failure_prefix: str) -> None:
        held = HeldUiProfiles.entry(path, time.time())
        openable = as_openable_profile(held)
        if openable is not None:
            self.open_bus(HeldBus(openable))
            return
        self.show_warning(f"{failure_prefix}: {held.label()}", "Bus")

    def open_held_profile(self, path) -> None:
        """Open the bus a newly-held profile names. Used by the bus-connect paste flow
        (`bus_connect._hold_pasted_profile`) after `hold_ui_profile` wrote the profile to
        the held directory. Reports through the warning channel when the held file is not
        openable, mirroring the failure path in `asked_peer` so a bad paste does not raise."""
        self._open_held_profile(path, "Pasted profile cannot open its bus")

    async def switch_bus(self, choice: BusChoice) -> None:
        """Swap the connection, not the app.

        The open tabs' views belong to the bus being left: they close, and its saved roster
        stays under its location for the next visit. The one coordination access then
        observes the chosen Core, which rebinds every view subscribed to it, and the tabs
        saved under the new Core's location open as this frontend's start opens them; a
        start still opening the launch's tabs finishes first.
        """
        await self.wait_operations(ApplicationStart)
        async with self.bus_switching:
            connection = await self.preparation.run_thread(self.connection_for, choice)
            await self.session_navigation.leave_bus()
            await self.coordination_access.switch_connection(connection)
            await self.open_saved_tabs()

    def ask_peer_for_profile(self, found: PeerBus) -> None:
        """Ask a discovered peer to hand over a profile, then open its bus."""
        self.run_operation(PeerProfileRequest, partial(self.asked_for_profile, found))

    async def asked_for_profile(self, found: PeerBus) -> None:
        """The ask runs in a thread: it is one ssh call to another machine, which on the UI
        loop would hold every frame for as long as that machine takes to answer."""
        try:
            asked = await self.preparation.run_thread(self.hold_peer_profile, found)
        except (OSError, ValueError, RuntimeError) as error:
            self.show_warning(str(error), "Bus")
            return
        self.asked_peer(asked)

    def hold_peer_profile(self, found: PeerBus) -> AskedPeer:
        core = self.coordination_access.open_current().core
        answer = core.call(CommsTailnetProfileTool(found=found, previous=TailnetProfiles.held_grants(found)))
        return answer.hold()

    def asked_peer(self, asked: AskedPeer) -> None:
        """What the peer answered: its bus, or the structured remediation for its refusal.

        A handed-over profile opens its bus directly; a refusal or non-answer goes through
        `BusConnectDecision.decision_for`, so the frontend offers tappable options
        (copy the setup command, paste a profile) instead of a shell-command banner the
        phone user cannot act on. The held family still gates openability — a fresh profile
        that reads back expired or unreadable is reported to the host's warning channel
        rather than treated as a success.
        """
        match asked:
            case HoldingPeerProfile(path=path):
                self._open_held_profile(
                    path, f"{asked.found.peer.name} handed over a profile this machine cannot open",
                )
            case _:
                self.offer_bus_connect(bus_connect.decision_for(asked, self))

    def tailnet_buses(self) -> tuple[PeerBus, ...]:
        """What the observed Core's tailnet reports on every peer: seconds of ssh, so it is
        called from a thread."""
        return self.coordination_access.open_current().core.call(CommsTailnetBusesTool()).peers

    def discover_buses(self) -> None:
        """Ask the tailnet which peers hold a bus, for every bus listing.

        Every frontend asks once when its window opens, so the welcome lists the tailnet's
        buses without sweeping it each time the welcome shows, and a picker the reader opens
        to choose asks again. Until the answer, each listing shows the last one
        (found_buses); the ssh sweep runs on the observed Core's machine, not this one.
        """
        self.run_operation(BusDiscovery, self.ask_tailnet)

    async def ask_tailnet(self) -> None:
        await self.wait_operations(ApplicationStart)
        try:
            # Tailnet discovery runs seconds of SSH across peers: keep it off the shared
            # `PreparationRuntime._threads` semaphore so it never starves view opens or renders.
            found = await asyncio.to_thread(self.tailnet_buses)
        except (OSError, ValueError, RuntimeError) as error:
            self.tailnet_answered(TailnetUnanswered(str(error)))
            return
        self.found_buses = found
        self.tailnet_answered(BusesFound(found))

    @abstractmethod
    def tailnet_answered(self, answer: TailnetAnswer) -> None:
        """Show ``answer`` in each bus listing this frontend has open."""

    lifetime_kind: ClassVar[type[ApplicationLifetime]] = ApplicationLifetime
    """What this frontend's start, background and end do; the terminal app adds its own."""

    @property
    def agent_processes(self) -> AgentProcesses:
        """Whether agent processes start here: the Core connection decides."""
        return self.coordination_access.connection.agent_processes

    @cached_property
    def sidebar_layout(self) -> SidebarLayout:
        """The one placement owner of this terminal's sidebars, kept in the settings file
        with every other setting, so an arrangement outlives the run in every frontend."""
        return SidebarLayout(self.saved_settings, TerminalOrigin.of(),
                             alone=lambda: self.selected_mode == WELCOME)

    def _record_sidebar_expanded(self, _key: str, _expanded: bool) -> None:
        snapshot = dict(self.sidebar_state.expanded)
        self.run_operation(
            SidebarExpansionKept,
            partial(self._save_sidebar_expanded, snapshot),
        )

    async def _save_sidebar_expanded(self, snapshot: dict[str, bool]) -> None:
        await (await self.get_db()).save_tree_expanded(TerminalOrigin.of(), snapshot)

    def keep_settings(self) -> None:
        """A change meant for the next start (a sidebar moved, resized, folded) reaches the
        settings file now, not only at a quit the platform may never send."""
        self.run_operation(SettingsKept, self.saved_settings.save)

    async def close_client(self) -> None:
        """Release the launch's client owners in the order they depend on each other:
        running operations first, then thread work and navigation, the observation's
        updates, the native views, the navigation reader, rendering, and the coordination
        access last. Accepted
        preparation survives its UI waiter, so the observer stays available until those
        workers and their read replies finish."""
        async with AsyncResourceRelease() as release:
            release.push_async_callback(self.coordination_access.close)
            release.push_async_callback(self.close_rendering)
            release.push_async_callback(self.navigation_reader.aclose)
            release.push_async_callback(self.close_native_views)
            release.push_async_callback(self.coordination_access.stop_observing)
            release.push_async_callback(self.thread_actions.close)
            release.push_async_callback(self.thread_navigation.close)
            release.push_async_callback(self.end_operations)
            release.push_async_callback(self.application.ended)

    @abstractmethod
    async def close_native_views(self) -> None:
        """Close this frontend's views of the open tabs; the tabs stay saved."""

    async def close_rendering(self) -> None:
        """Join this launch's render work and stop its render processes: the renderer every
        frontend submits to (`render_processes`) ends its submissions, then the preparation
        runtime under it closes. Textual's app closed the renderer; Qt's closed the runtime
        directly and left the renderer's submissions open (2026-11-22: NRA's
        sibling-override-step finding)."""
        await self.render_processes.aclose()

    @abstractmethod
    def connection_for(self, choice: BusChoice) -> CoreConnection:
        """The connection ``choice`` names, read by the parser this frontend launches with."""

    def start_client(self) -> None:
        """How every frontend starts: observe the connection's Core, checking its route
        once a second so a bus that drops (an install restarting Core, a network blip) or
        changes opens again on the next check and every subscribed view rebinds to it; then
        this frontend's own start, and one ask of the tailnet for its bus listings. Each frontend once wrote this sequence itself, and the Qt
        copy left out the route check, so a dropped bus never came back on the phone.

        First, work on this loop that fails with nobody waiting for it is shown from now on
        (`CommsHost.hear_lost_failures`), in both frontends: the Qt start alone asked for
        it at first, and a frontend that does not ask keeps such failures to itself.

        Background threads (Core reads, preparation, the live connection) give the GIL back
        to the UI thread within 1 ms instead of Python's 5 ms: a third of a phone's frame. The
        terminal app alone asked for it until 2026-11-30."""
        sys.setswitchinterval(0.001)
        self.hear_lost_failures()
        self.coordination_access.start()
        self.begin_frontend()

    @abstractmethod
    def begin_frontend(self) -> None:
        """This frontend's own start, after observation begins: its window and saved tabs."""

    async def open_saved_tabs(self) -> None:
        """Open the tabs the observed Core saved, as this frontend's start opens them."""
        await self.application.open_saved_tabs()

    @abstractmethod
    def show_history_step(self, mode: str) -> Awaitable[object]:
        """Show the tab a history step selected, in the native view."""

    async def get_db(self) -> DB:
        """Get an instance of the database."""
        db = DB()
        return db

    @property
    def session_tracker(self) -> SessionTracker:
        return self._session_tracker

    def has_session(self, mode: str) -> bool:
        return self.session_navigation.session_details(mode) is not None

    def close_session(self, mode: str) -> None:
        self.session_navigation.events.publish(session_requests.SessionClose(mode))

    def open_direct_messages(self, target: str) -> None:
        self.session_navigation.direct_messages(target)

    # Hamburger-menu capabilities: a frontend with a real screen for each overrides
    # these to push its screen; frontends without one inherit the default notice so
    # the menu entry still appears and tells the user it's not yet available on this
    # toolkit. Keeping the capability on ClientApplication (not on the Action class)
    # lets `ApplicationAction.menu(app)` list the same items on every frontend; the
    # per-frontend screen is behind one polymorphic call, not a parallel class tree.

    def open_bus_switcher(self) -> None:
        """Open the bus picker (local or remote). Textual's `ToadApp` pushes
        `BusChoices`; Qt will get its own picker — stub notice meanwhile."""
        self.show_info("Bus picker is not yet available on this frontend.",
                       "Switch bus")

    async def edit_settings(self) -> None:
        """Edit persistent application preferences. Textual pushes `SettingsScreen`
        and saves on close; Qt will get its own editor — stub notice meanwhile."""
        self.show_info("Settings editor is not yet available on this frontend.",
                       "Settings")

    async def open_team_board(self) -> None:
        """Open the live team board. Textual pushes `TeamPage`; Qt stub notice."""
        self.show_info("Team board is not yet available on this frontend.",
                       "Team")

    async def open_comms_servers(self) -> None:
        """Open the live ZMQ comms server browser. Qt opens `QtCommsServerWindow`."""
        self.show_info("Comms ZMQ server browser is not yet available on this frontend.",
                       "Comms ZMQ servers")

    async def open_keymap_browser(self) -> None:
        """Browse and change keybindings. Textual pushes `KeymapScreen`; Qt stub notice."""
        self.show_info("Keymap browser is not yet available on this frontend.",
                       "Keymap")

    async def open_command_palette(self) -> None:
        """Open the fuzzy command palette (actions + quick thread/channel jumps)."""
        self.show_info("Command palette is not yet available on this frontend.",
                       "Command palette")

    async def open_message_search(self) -> None:
        """Open full-text message search across channels and DMs."""
        self.show_info("Message search is not yet available on this frontend.",
                       "Search messages")

    def active_checkout_path(self) -> Path:
        """Checkout path of the currently viewed thread/session, falling back to project_dir."""
        project = self.workspace_sessions.navigation_owner().view_project()
        return project.path if project is not None else self.session_navigation.selected_project().path

    @property
    def welcome_hints(self) -> str:
        """The gesture/shortcut hint line rendered below the welcome's row list.
        Textual overrides with its keyboard shortcuts; Qt overrides with touch
        gestures. Default raises so a frontend that forgets to override is loud,
        not silently blank.

        Mirrors the shape `WelcomeScreen.HINTS` carries on Textual at
        `src/toad/screens/welcome.py:242`; keeping it on the app (rather than
        on each Welcome screen class) means the content is owned per-frontend
        but called once from both Welcome implementations via `self.app.welcome_hints`."""
        raise NotImplementedError(
            f"{type(self).__name__} must override welcome_hints — the welcome's "
            f"hint line is frontend-specific (keyboard vs touch) and the default "
            f"raises rather than silently hiding the line."
        )

    @property
    def open_tabs(self) -> tuple[OpenTab, ...]:
        return self.session_navigation.tabs
