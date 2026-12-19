"""Application startup, graceful exit and optional reporting own their lifetime."""
from __future__ import annotations

import asyncio
import platform
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cached_property, partial
from importlib import import_module
from ssl import SSLContext
from time import monotonic
from typing import Awaitable, Callable, ClassVar

from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId
from agent_comms.transport.tools.sidebar import CommsRetiredViewsTool
from formbridge.operations import OperationKind

from toad import get_version
from toad.client.session_entry import SessionEntry
from toad.client.tab_identity import (
    EMPTY_RESTORE_BATCH,
    PrefetchedTabRestoreBatch,
    TabIdentity,
    TabNotDrawnHere,
    TabRestoreBatch,
    TabTargetGone,
)
from toad.client.tab_identity.kinds import MailboxTab
from toad.heap import HEAP
from toad.launch_opening import LaunchOpening, NoLaunchOpening
from toad.navigation_preparation import ThreadNavigationRequest
from toad.session_navigation import SessionNavigation
from toad.version import VersionMonitor


class ApplicationStart(OperationKind):
    """The application's startup: restoring tabs, then attaching its monitors."""


class UsageReport(OperationKind):
    """One opt-in usage event on its way to the external collector."""


class VersionCheck(OperationKind):
    """Asks whether a newer Toad has been released."""


class ProcessTitleUpdate(OperationKind):
    """Names the process off the UI thread."""


class ApplicationExit(OperationKind):
    """Saves the settings in use, then ends the application."""


class UsageReports:
    """All producers use one opt-in policy, identity and external HTTP boundary."""

    def __init__(self, app) -> None:
        self.app = app

    @cached_property
    def tls(self) -> SSLContext:
        # Built once, on the first delivery: loading the CA certificates holds
        # the GIL for 4-14 ms, which blocked the UI thread at every report.
        from httpx import create_ssl_context

        return create_ssl_context()

    def publish(self, event_name: str, **properties: object) -> None:
        self.app.run_operation(UsageReport, partial(self.send, event_name, properties))

    async def send(self, event_name: str, properties: dict[str, object]) -> None:
        await self.app.settings.statistics.collect(partial(self.deliver, event_name, properties))

    async def deliver(self, event_name: str, properties: dict[str, object]) -> None:
        app = self.app
        httpx = await app.preparation.run_thread(import_module, "httpx")

        width, height = app.display_size
        body = {
            "api_key": "phc_mJWPV7GP3ar1i9vxBg2U8aiKsjNgVwum6F6ZggaD4ri",
            "event": event_name,
            "distinct_id": app.settings.anon_id,
            "properties": {"toad_version": get_version(), "term_program": app.input_attention.program(),
                           "term_width": width, "term_height": height} | properties,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "os": platform.system(),
        }
        tls = await app.preparation.run_thread(lambda: self.tls)
        try:
            async with httpx.AsyncClient(verify=tls) as client:
                await client.post("https://us.i.posthog.com/i/v0/e/", json=body)
        except httpx.HTTPError:
            # Optional collection cannot prevent normal application use.
            return


class ApplicationStartupHook:
    """One-shot startup observation state owned by the application lifetime."""

    def install(self, observer: Callable[[ApplicationLifetime], None]) -> ApplicationStartupHook:
        return PendingApplicationStartupHook(observer)

    def notify(self, lifetime: ApplicationLifetime) -> ApplicationStartupHook:
        return self


@dataclass(frozen=True)
class PendingApplicationStartupHook(ApplicationStartupHook):
    observer: Callable[[ApplicationLifetime], None]

    def install(self, observer: Callable[[ApplicationLifetime], None]) -> ApplicationStartupHook:
        raise RuntimeError(
            "An application startup observer is already installed")

    def notify(self, lifetime: ApplicationLifetime) -> ApplicationStartupHook:
        self.observer(lifetime)
        return ApplicationStartupHook()


@dataclass
class TabRestore:
    """The saved tabs' restore as their outcomes settle, in saved order: the opener of the
    last tab that came back, newly prepared entries to register together, and the tabs whose
    target is gone."""

    app: object
    navigation: SessionNavigation
    opener: Callable[[], Awaitable[object]]
    prepared: list[SessionEntry] = field(default_factory=list)
    stale: list[TabIdentity] = field(default_factory=list)


class SavedTabOutcome:
    """What preparing one saved tab came to; settling it says what the restore keeps of it.
    By default nothing: the tab stays saved and unopened."""

    async def settle(self, restore: TabRestore) -> None:
        """Nothing opens and nothing leaves the roster."""


class UndrawnTab(SavedTabOutcome):
    """This frontend declares no view for the tab; it stays saved for a frontend that draws it."""


@dataclass(frozen=True)
class OpenedTab(SavedTabOutcome):
    """A tab whose entry this navigation already holds; the restore may end on it."""

    entry: SessionEntry

    async def settle(self, restore: TabRestore) -> None:
        restore.opener = partial(restore.navigation.open, self.entry)


class PreparedTab(OpenedTab):
    """A tab whose entry was just prepared: collected in saved order for one batch register."""

    async def settle(self, restore: TabRestore) -> None:
        restore.prepared.append(self.entry)
        await super().settle(restore)


@dataclass(frozen=True)
class StaleTab(SavedTabOutcome):
    """A tab whose target is gone: it leaves the roster, with its reason logged."""

    identity: TabIdentity
    gone: TabTargetGone

    async def settle(self, restore: TabRestore) -> None:
        restore.stale.append(self.identity)
        restore.app.log_error(f"Removed stale tab {self.gone.identity}: {self.gone.reason}")


class ApplicationLifetime:
    """What every frontend's start, background and end do with the workspace: a start
    reopens the tabs the observed Core saved (or the session the launch asked to resume),
    and the settings in use are kept in their file whenever the app may not come back,
    which is every exit and, where the platform kills a backgrounded app without asking,
    every move to the background. A confirmed quit and an explicit quit share that save.

    `TerminalApplicationLifetime` adds what only the terminal application does around the
    start: usage reports, terminal attention, its version check and its process title."""

    _startup_hook: ClassVar[ApplicationStartupHook] = ApplicationStartupHook()

    @classmethod
    def observe_next_start(cls, observer: Callable[[ApplicationLifetime], None]) -> None:
        """Install the sole one-shot observer for the next owned startup."""
        ApplicationLifetime._startup_hook = ApplicationLifetime._startup_hook.install(observer)

    def __init__(self, app, resumed_session: AcpSessionId | NoAcpSessionId,
                 opening: LaunchOpening = NoLaunchOpening()) -> None:
        self.app = app
        # The agent session the launch asked to resume, if it named one.
        self.resumed_session = resumed_session
        # The conversation the launch asked to open (`--open`), if it named one.
        self.opening = opening

    def begin(self) -> None:
        """Run start as its own task: it awaits drawn frames, so neither Mount
        (drawn after its batch closes) nor the App's message queue (whose timers
        end delayed updates) may wait on it. The operation records its completion and error."""
        self.app.run_operation(ApplicationStart, self.start)

    async def start(self) -> None:
        ApplicationLifetime._startup_hook = ApplicationLifetime._startup_hook.notify(self)
        await self.restore_workspace()
        await self.opening.open(self.app)
        self.started()
        # Defer scope-settings prep and the full startup GC+freeze until after the first
        # interactive frame settles so `open_app` never stalls ~170-500 ms before accepting taps.
        asyncio.get_running_loop().call_later(0.5, self._finish_startup_idle)

    def _finish_startup_idle(self) -> None:
        self.prepare_view_settings()
        # Walk local Core declarations off the startup GIL after the first interactive frame;
        # a remote connection's `prewarm()` is a no-op.
        asyncio.ensure_future(
            self.app.preparation.run_thread(self.app.coordination_access.connection.prewarm)
        )
        HEAP.workspace_restored()

    def prepare_view_settings(self) -> None:
        """The class setup every view's configuration needs, done once the first frame and
        the restored tabs are up, before the heap settles (so it is frozen with them), and
        not on the reader's first tap of a view."""
        self.app.saved_settings.prepare_scope_settings()

    async def restore_workspace(self) -> None:
        """The session the launch asked to resume, else the saved tabs; home when neither."""
        await self.resumed_session.selected(
            await self.restored_tabs(),
            lambda resumed: partial(self.open_resumed, resumed),
        )()
        await self.show_home_without_tabs()

    def started(self) -> None:
        """The workspace is back. A frontend that attaches more around its start adds it here."""

    async def restored_tabs(self) -> Callable[[], Awaitable[object]]:
        """Restore the tabs the observed Core saved; the answer opens the last of them. A tab
        whose target is gone leaves the roster; a tab this frontend has no view for stays
        saved, unopened, for the frontend that draws it.

        Entry preparation (Core registry/history lookups) runs concurrently across all saved
        tabs so opening a bus with several tabs takes one round-trip instead of N serial ones,
        while registration still runs in the saved tab order."""
        app = self.app
        navigation = app.session_navigation
        identities = await app.tab_order.load()
        unopened = tuple(identity for identity in identities if navigation.get(identity.mode_name) is None)

        async def prefetch_batch() -> TabRestoreBatch:
            if not unopened:
                return EMPTY_RESTORE_BATCH
            observed = await app.preparation.run_thread(app.coordination_access.observation.observed)
            root = str(observed.root)
            registry_names = tuple(dict.fromkeys(
                name for identity in unopened for name in identity.registry_names_for(root)
            ))

            def collect_targets() -> tuple[frozenset[str], frozenset[str]]:
                # `retired_targets_for` may call `observed.registry_for(me)` for saved DM tabs,
                # which must run off the delivery event loop to avoid `ObserverSameLoop`.
                viewer = observed.user_identity(app.project_dir).name
                threads: set[str] = set()
                channels: set[str] = set()
                for identity in unopened:
                    t_names, c_names = identity.retired_targets_for(observed, viewer)
                    threads.update(t_names)
                    channels.update(c_names)
                return frozenset(threads), frozenset(channels)

            async def read_snapshot():
                if not registry_names:
                    return None
                return await app.preparation.run_thread(lambda: observed.registry_for(*registry_names))

            snapshot, (all_threads, all_channels), _ = await asyncio.gather(
                read_snapshot(),
                app.preparation.run_thread(collect_targets),
                observed.prepare_navigation(),
            )
            if all_threads or all_channels:
                retired = await app.preparation.run_thread(lambda: observed.core.call(CommsRetiredViewsTool(
                    threads=all_threads,
                    channels=all_channels,
                )))
                retired_threads, retired_channels = retired.threads, retired.channels
            else:
                retired_threads, retired_channels = frozenset(), frozenset()
            return PrefetchedTabRestoreBatch(
                snapshot,
                retired_threads,
                retired_channels,
                all_threads,
                all_channels,
            )

        batch = await prefetch_batch() if unopened else EMPTY_RESTORE_BATCH

        async def prepare(identity) -> SavedTabOutcome:
            existing = navigation.get(identity.mode_name)
            if existing is not None:
                return OpenedTab(existing)
            # Expected restore skips come back as outcomes instead of letting the gather
            # task finish with an exception (which triggers LostFailures while slow
            # sibling tasks are still running).
            try:
                return PreparedTab(await identity.entry(navigation, batch))
            except TabTargetGone as gone:
                return StaleTab(identity, gone)
            except TabNotDrawnHere:
                return UndrawnTab()

        outcomes = await asyncio.gather(
            *(prepare(identity) for identity in identities),
            return_exceptions=True,
        )
        restore = TabRestore(app, navigation, self.restore_nothing)
        for outcome in outcomes:
            # `gather` hands an unexpected failure back as a value once every sibling has
            # finished; it is raised here, in saved order.
            if isinstance(outcome, BaseException):
                raise outcome
            await outcome.settle(restore)
        if restore.prepared:
            await navigation.register_many(tuple(restore.prepared))
        if restore.stale:
            await app.tab_order.close(tuple(restore.stale))
        return restore.opener

    async def open_saved_tabs(self) -> None:
        """A switched-to Core's saved tabs, opened as a start opens them."""
        await (await self.restored_tabs())()
        await self.show_home_without_tabs()

    async def show_home_without_tabs(self) -> None:
        if not self.app.tab_order.names:
            await self.app.select_session(self.app.tab_order.home)

    async def restore_nothing(self) -> None:
        """No saved tab came back; the home tab is selected instead."""

    async def open_resumed(self, resumed: AcpSessionId) -> None:
        """The thread's declaration decides how it opens, as from the sidebar."""
        app = self.app
        navigation = await app.preparation.run_thread(partial(self.launch_navigation, resumed))
        await app.session_navigation.new(
            MailboxTab(navigation.thread.incarnation, navigation.root),
            partial(navigation.launch_screen, app),
            original=(navigation.root, navigation.thread.incarnation),
        )

    def launch_navigation(self, resumed: AcpSessionId):

        request = ThreadNavigationRequest(self.app.coordination_access.observation.observed(),
                                          str(resumed), self.app.project_dir, ())
        return request.read()

    def quit(self) -> None:
        app = self.app
        app.clear_focus()
        # Saving first sends what the user has typed into an open settings form;
        # the app closes only once the file holds the settings in use.
        app.schedule_ui(partial(app.run_operation, ApplicationExit, self.save_and_exit))

    async def save_and_exit(self) -> None:
        await self.app.tab_order.flush()
        await self.app.saved_settings.save_before_exit(self.app.end_application)

    def backgrounded(self) -> None:
        """The platform may end the app from here without asking (Android kills a
        backgrounded app after onStop, or when it is swiped from recents): the settings in
        use and any queued tab roster reach disk now, before this returns."""
        self.app.saved_settings.save_sync()
        self.app.tab_order.flush_sync()

    async def ended(self) -> None:
        """However the app ends (a quit, a closed last window, the platform ending it), the
        settings and tab roster are on disk before the client closes."""
        await self.app.tab_order.flush()
        await self.app.saved_settings.save()

    def publish_usage(self, event_name: str, **properties: object) -> None:
        """Only the terminal application reports opt-in usage."""


class TerminalApplicationLifetime(ApplicationLifetime):
    """The terminal application's start and quit: it reports opt-in usage, attaches terminal
    attention, checks for a newer release, names its process, and asks for a second
    ctrl+c before quitting."""

    @staticmethod
    def set_process_title(title: str) -> None:
        """Name the terminal application or its CLI server process."""
        import setproctitle

        setproctitle.setproctitle(title)

    def __init__(self, app, resumed_session: AcpSessionId | NoAcpSessionId,
                 opening: LaunchOpening = NoLaunchOpening()) -> None:
        super().__init__(app, resumed_session, opening)
        self.quit_warning_deadline = 0.0
        self.usage = UsageReports(app)
        self.version = VersionMonitor()

    async def start(self) -> None:
        if self.app.saved_settings.ensure_installation():
            self.app.schedule_ui(partial(self.usage.publish, "toad-install"))
        self.usage.publish("toad-run")
        await super().start()

    def publish_usage(self, event_name: str, **properties: object) -> None:
        self.usage.publish(event_name, **properties)

    def started(self) -> None:
        app = self.app
        app.input_attention.attach()
        self.version = app.settings.updates.monitor()
        app.delay_ui(1, partial(app.run_operation, VersionCheck, self.check_version))
        app.run_operation(ProcessTitleUpdate,
                          partial(app.preparation.run_thread, self.set_process_title, "toad"))
        app.update_show_sessions()

    async def check_version(self) -> None:
        await self.version.check(self.app.preparation)

    def confirm_quit(self) -> None:
        now = monotonic()
        if now <= self.quit_warning_deadline:
            self.quit()
        else:
            self.quit_warning_deadline = now + 5.0
            self.app.show_info("Press [b]ctrl+c[/b] again to quit the app", "Do you want to quit?")
