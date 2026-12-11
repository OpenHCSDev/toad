"""Opening and closing sessions use the existing workspace's declared factories."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import cast

from agent_comms.cli_verbs.cli_command import CreatesThread
from agent_comms.errors import (
    RelationViolationError,
    RouteChangedError,
    UnknownChannelError,
    UnregisteredThreadError,
)
from agent_comms.messaging.channel_targets import ProjectTarget
from agent_comms.messaging.revision_views import RegistrationsView
from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId
from agent_comms.presentation import NoRevision, ReadState
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.registry.agent_settings_wire import SettingsScopeContext
from agent_comms.transport.tools.sidebar import CommsRetiredViewsTool
from agent_comms.ui_model.sidebar import ThreadRowModel
from formbridge.operations import ExclusiveKind, OperationKind

from toad.client.pending import ActionRunning, awaited
from toad.no_worker import UnitTask
from toad.client.agent_schema import AgentDefinition
from toad.client.agents import AgentNotFound, read_agents
from toad.core import events as core_events
from toad.core import session_requests
from toad.client.db import SessionMeta
from toad.core.link_context_changed import CoreEventStream
from toad.launch_binding import (
    AgentAttached,
    AgentBinding,
    AgentSession,
    StartsSessions,
)
from toad.navigation_preparation import CommsNavigationRequest, ThreadNavigationRequest
from toad.navigation_target import DirectTarget, HistoryRouted
from toad.client.history_entry import HistorySessionEntry
from toad.client.menu_entry import MenuEntry
from toad.client.session_entry import NativeSessionEntry, PreviewSessionEntry, SessionEntry
from toad.client.session_scope import SessionScope
from toad.session_host import NavigationHost, SessionNavigator
from toad.client.session_tracker import OpenTab, SessionDetails
from toad.client.tab_identity import EMPTY_RESTORE_BATCH, SessionTabIdentity, TabRestoreBatch, TabTargetGone
from toad.client.tab_identity.kinds import AcpTab, CommsTab, MailboxTab, PreviewTab
from toad.target_commands import TargetContext
from toad.thread_actions import ThreadAction


@awaited(ActionRunning)
class DirectMessagesOpen(OperationKind):
    """Opens a direct-message conversation through the navigating view."""


@awaited(ActionRunning)
class ChannelsReveal(OperationKind):
    """Shows the channels sidebar, opening the newest session first when none is selected."""


@awaited(ActionRunning)
class NewThreadForm(OperationKind, ExclusiveKind):
    """Prepares and opens the new-thread form; a newer request supersedes one running."""


@dataclass(frozen=True)
class Detached:
    """Tabs closed together: their entries and the views the workspace let go. None of them
    was the selected tab, so nothing shown retires and the selection stays where it is."""

    members: tuple[SessionEntry, ...]
    views: tuple[SessionScope, ...]

    async def retire_returning_view(self) -> None:
        """No selected view closed: nothing shown retires."""

    async def return_from(self, sessions: SessionNavigation) -> None:
        """The selection stays where it is."""


@dataclass(frozen=True)
class DetachedSelected(Detached):
    """The selected tab closed with these and had no open view: the app returns from it."""

    returning: SessionEntry

    async def return_from(self, sessions: SessionNavigation) -> None:
        await self.returning.return_to(sessions)


@dataclass(frozen=True)
class DetachedSelectedView(DetachedSelected):
    """The selected tab closed with its open view, which retires before the app moves on."""

    returning_view: SessionScope

    async def retire_returning_view(self) -> None:
        await self.returning_view.retire_presentation()


class TabElement:
    """An open tab as a pointer finds it: Textual's `SessionLabel`, Qt's `QtTabAt`. Its menu
    is declared here, from the navigator's `tab_menu`, and each toolkit only draws the
    entries; a toolkit tab that built its own fails `tests/model/test_menu_owners.py`."""

    app: object
    mode_name: str

    def menu_entries(self) -> tuple[MenuEntry, ...]:
        return self.app.session_navigation.tab_menu(self.mode_name)


class SessionNavigation(StartsSessions, SessionNavigator):
    def __init__(self, app: NavigationHost) -> None:
        self.app = app
        self.events = CoreEventStream(self)
        self.entries: dict[str, dict[str, SessionEntry]] = {}
        self._retire_task: UnitTask | None = None
        self._retire_requested = False
        # The Core revision the last retirement pass started from.
        self._retired_at: ReadState = NoRevision()
        self._closing_retired: set[asyncio.Future] = set()

    def direct_messages(self, target: str | None = None):
        """Capture the navigating view once; every DM entry point opens through it."""

        owner = self.app.workspace_sessions.navigation_owner()
        operation = (
            owner.open_direct_messages
            if target is None
            else partial(owner.open_sidebar_target, DirectTarget(target))
        )
        self.app.run_operation(DirectMessagesOpen, operation)

    def bind_events(self) -> None:
        """Every frontend: the workspace requests published on this navigator (a tab's close,
        `ClientApplication.close_session`) apply here, and each Core observation is read for
        retired views on the UI thread. The navigator holds both subscriptions."""
        self._subscriptions = (
            self.events.subscribe(session_requests.WorkspaceSessionRequest, self.requested),
            self.app.coordination_access.events.subscribe(core_events.CoordinationObserved,
                                                          self.coordination_observed),
        )

    def requested(self, request: session_requests.WorkspaceSessionRequest, subscription) -> None:
        self.app.run_operation(session_requests.SessionRequestApply, partial(request.apply, self))

    def coordination_observed(self, event: core_events.CoordinationObserved, subscription) -> None:
        self.app.schedule_ui(partial(self.observed, event))

    async def reveal(self) -> None:

        app = self.app
        if await app.reveal_sidebar():
            return
        sessions = app.session_tracker.ordered_sessions
        if not sessions:
            app.show_info("No sessions are open", "Sessions")
            return
        await app.select_session(sessions[-1].mode_name)
        await app.reveal_sidebar()

    @property
    def members(self) -> tuple[SessionEntry, ...]:
        return tuple(
            entry for group in self.entries.values() for entry in group.values()
        )

    @property
    def processes(self):
        """Borrow connections from actual native sources; keep no second roster."""
        return tuple(
            process
            for member in self.members
            if (source := member.source(self)) is not None
            for process in source.operational_binding.borrowed_processes()
        )

    def get(self, mode: str | None) -> SessionEntry | None:
        return next(
            (group[mode] for group in self.entries.values() if mode in group), None
        )

    def source(self, mode: str) -> SessionScope | None:
        entry = self.get(mode)
        return entry.source(self) if entry else None

    def session_details(self, mode: str | None) -> SessionDetails | None:
        entry = self.get(mode)
        return self.app.session_tracker.get_session(entry.identity) if entry else None

    async def mailbox_entry(self, identity: MailboxTab, batch: TabRestoreBatch = EMPTY_RESTORE_BATCH) -> SessionEntry:
        def prepare():
            observed = self.app.coordination_access.observation.observed()
            if not observed.observes(identity.root):
                raise TabTargetGone(identity, f"Mailbox belongs to another bus: {identity.root}")
            snapshot = batch.snapshot_for(observed, identity.key.name)
            name = snapshot.canonical_name(identity.key.name)
            if not identity.key.matches_recorded_name(name, snapshot):
                raise TabTargetGone(identity, f"Mailbox thread was replaced: {identity.key}")
            return ThreadNavigationRequest(observed, name, self.app.project_dir, ()).read_from(snapshot)

        prepared = await self.app.preparation.run_thread(prepare)
        return self.native_entry(
            identity, partial(prepared.launch_screen, self.app),
            title=prepared.thread.name,
            original=(prepared.root, prepared.thread.incarnation),
        )

    def preview_entry(self, identity: PreviewTab) -> PreviewSessionEntry:
        return self.app.session_entries.declared_for(identity)(identity, identity.key)

    async def history_entry(self, identity: CommsTab, batch: TabRestoreBatch = EMPTY_RESTORE_BATCH) -> HistorySessionEntry:
        project = self.app.project_dir
        opened = await self.app.preparation.run_thread(lambda: HistorySessionEntry.reopened(
            identity, self.app.coordination_access.observation.observed(), project, batch))
        return self.app.session_entries.declared_for(identity)(identity, opened, project)

    def thread_row(self, row: ThreadRowModel) -> ThreadRowModel:
        """A thread's row as this app shows it, with the state of each open session of it."""
        for entry in self.members:
            row = entry.thread_row(self, row)
        return row

    async def reconnect(self, selected, targets: tuple[str, ...]) -> None:
        if not targets:
            return
        originals = self.members
        snapshot = await self.app.preparation.run_thread(
            lambda: selected.observed(self.app.coordination_access).registry_for(*targets)
        )
        for member in originals:
            await member.reconnect(self, selected, snapshot, targets)

    def bind_opened(
        self,
        view: SessionScope,
        *,
        original: tuple[str, ThreadIncarnation],
        name: str,
        project: Checkout,
    ) -> None:
        """Bind the accepted source facts before preparing its native resources."""
        entry = cast(NativeSessionEntry, self.get(view.id))
        view.bind_project(project)
        root, owner = original
        view.bind_thread(owner, root)
        entry.details.bind_initial_identity(name)
        self.publish()

    def publish(self) -> None:
        self.app.events.publish(core_events.OpenTabsChanged())
        self.app.update_show_sessions()

    def views_retired(self, root, retired) -> None:
        """Close the open views on ``root`` whose sources the observation service found retired."""
        root = str(root)
        removed = tuple(
            member.mode
            for member in self.members
            if (
                any(
                    owner == root and identity in retired.threads
                    for owner, identity in member.original_threads(self)
                )
                or any(
                    owner == root and target in retired.channels
                    for owner, target in member.original_channels()
                )
            )
        )
        if removed:
            detached = self.detach(removed)
            task = asyncio.ensure_future(self.finish(detached))
            self._closing_retired.add(task)
            task.add_done_callback(self._closing_retired.discard)

    async def register(self, entry: SessionEntry, *, after: str | None = None) -> None:
        """Keep the logical tab without mounting or selecting its native resources."""
        app = self.app
        existing = self.get(entry.mode)
        if existing is entry:
            return
        if existing is not None:
            raise ValueError(f"Logical session already registered: {entry.mode}")
        self.entries.setdefault(entry.owner_mode, {})[entry.mode] = entry
        previous = self.get(after)
        await app.tab_order.open(entry.identity, after=previous.identity if previous else None)
        self.publish()

    async def register_many(self, entries: tuple[SessionEntry, ...]) -> None:
        """Register restored logical tabs in one roster sync and one tab-bar publish."""
        added: list[SessionEntry] = []
        for entry in entries:
            existing = self.get(entry.mode)
            if existing is entry:
                continue
            if existing is not None:
                raise ValueError(f"Logical session already registered: {entry.mode}")
            self.entries.setdefault(entry.owner_mode, {})[entry.mode] = entry
            added.append(entry)
        if not added:
            return
        await self.app.tab_order.open_many(tuple(entry.identity for entry in added))
        self.publish()

    async def open(self, entry: SessionEntry, *, after: str | None = None) -> str:
        await self.register(entry, after=after)
        app = self.app
        await app.select_session(entry.mode)
        await entry.ready(self)
        return entry.mode

    async def new(
        self,
        identity: SessionTabIdentity,
        factory: Callable[[], SessionScope],
        *,
        title: str = "New Session",
        original=None,
    ) -> SessionDetails:
        entry = self.native_entry(identity, factory, title=title, original=original)
        await self.open(entry)
        return self.app.session_tracker.sessions[identity]

    def native_entry(
        self,
        identity: SessionTabIdentity,
        factory: Callable[[], SessionScope],
        *,
        title: str = "New Session",
        original=None,
    ) -> SessionEntry:
        existing = self.get(identity.mode_name)
        if existing is not None:
            return existing
        details = self.app.session_tracker.new_session(identity, title=title)
        return self.app.session_entries.declared_for(identity)(details, factory, original)

    async def saved(
        self, agent: AgentDefinition, project: Checkout, *,
        title: str = "New Session", agent_session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId(),
    ) -> AcpTab:
        """A native session is saved before it opens; its row is the tab's identity."""
        database = await self.app.get_db()
        return AcpTab(await database.session_new(
            title, agent.name, agent.identity, agent_session_id,
            meta=SessionMeta(cwd=project, agent_data=agent),
        ))

    async def launch(
        self,
        agent_identity: str,
        *,
        agent_session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId(),
        session_pk: int | None = None,
        project: Checkout,
        initial_prompt: str | None = None,
    ) -> None:
        try:
            entry = await self.launch_entry(
                agent_identity, agent_session_id=agent_session_id,
                session_pk=session_pk, project=project, initial_prompt=initial_prompt,
            )
        except AgentNotFound as error:
            self.app.show_warning(str(error), "Launch agent")
        else:
            await self.open(entry)

    async def launch_entry(
        self,
        agent_identity: str,
        *,
        agent_session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId(),
        session_pk: int | None = None,
        project: Checkout,
        initial_prompt: str | None = None,
    ) -> SessionEntry:

        app = self.app
        database = await app.get_db()
        fresh: Callable[[AgentDefinition], AgentBinding] = AgentAttached
        make_binding = agent_session_id.selected(
            fresh, lambda resumed: partial(AgentSession, session_id=resumed)
        )
        existing = next(
            (
                identity
                for identity, origin in app.workspace_sessions.views.items()
                if agent_session_id.selected(False, partial(origin.matches_launch, agent_identity))
            ),
            None,
        )
        if existing is not None:
            return self.entries[existing][existing]
        agent, title = None, None
        if session_pk is not None:
            saved = await database.session_get(session_pk)
            if saved is not None:
                title, agent = saved.title, saved.meta_json.agent_data
        if agent is None:
            agents = await read_agents()
            try:
                agent = agents[agent_identity]
            except KeyError as error:
                raise AgentNotFound(agent_identity) from error
        tab = (
            AcpTab(session_pk) if session_pk is not None
            else await self.saved(agent, project, title=title or "New Session",
                                  agent_session_id=agent_session_id)
        )
        return self.native_entry(
            tab,
            partial(
                self.app.session_entries.declared_for(tab).session_view,
                self.app,
                project,
                make_binding(agent),
                session_pk=tab.key,
                initial_prompt=initial_prompt,
            ),
            title=title or "New Session",
        )

    def selected_project(self) -> Checkout:
        """The selected tab's project, or the launch's when no tab holds one."""
        app = self.app
        if (view := app.workspace_sessions.views.get(app.selected_mode)) is not None:
            if (project := view.view_project()) is not None:
                return project
        try:
            return app.workspace_sessions.origin(app.selected_mode).require().project_path
        except RelationViolationError:
            return app.project_dir

    def open_thread_form(self, project: Checkout) -> None:
        app = self.app
        context = app.workspace_sessions.navigation_owner().navigation_context
        app.run_operation(NewThreadForm, partial(self.collect_thread_form, app.selected_mode, project,
                                               settings_context=context.settings_context))

    async def collect_thread_form(self, mode: str, project: Checkout,
                                  *, settings_context: SettingsScopeContext) -> None:
        """Prepare the new-thread form off the UI thread; open it if its tab is still selected."""
        app = self.app

        def prepare():
            ctx = TargetContext(app, app.coordination_access.observation.observed(),
                                ProjectTarget(project), "", project, mode,
                                settings_context=settings_context)
            definition = next(action for action in ctx.available_actions()
                              if issubclass(action.declaration, CreatesThread))
            return partial(ThreadAction.collect, ctx, definition)

        open_form = await app.preparation.run_thread(prepare)
        if app.selected_mode == mode:
            open_form()

    async def start_agent_session(self, binding: AgentAttached, project: Checkout) -> None:
        tab = await self.saved(binding.agent, project)
        await self.new(tab, partial(self.app.session_entries.declared_for(tab).session_view,
                                    self.app, project, binding, session_pk=tab.key))

    async def history(self, *, project_path: Checkout, route: HistoryRouted,
                      settings_context: SettingsScopeContext = SettingsScopeContext.global_only()) -> str:
        """Open, or select, the owner's one tab for a conversation on the app's bus."""
        app = self.app
        try:
            observed = await app.preparation.run_thread(app.coordination_access.observation.observed)
            requested_root = str(observed.root)
            prepared = await app.navigation_reader.read(
                CommsNavigationRequest(observed, project_path, route, settings_context=settings_context)
            )
        except (UnknownChannelError, UnregisteredThreadError, RouteChangedError) as error:
            app.show_error(error, "Comms target unavailable")
            return app.selected_mode
        if prepared is None:
            return app.selected_mode
        if not await app.preparation.run_thread(
            lambda: app.coordination_access.current(requested_root)
        ):
            return app.selected_mode
        # The history entry is the only owner of this typed key. Workspace
        # factories carry its identity, so no key-to-mode mirror can go stale.
        identity = CommsTab(prepared.key.conversation, prepared.key.root)
        entry = await self.show(
            prepared.key.conversation.view_identity(prepared.key),
            lambda: self.app.session_entries.declared_for(identity)(identity, prepared, project_path),
            self.open,
        )
        entry.settings_context = settings_context
        app.workspace_sessions.require(entry.mode).select_settings_parent(settings_context)
        return entry.mode

    async def show(self, address: object, build: Callable[[], SessionEntry],
                   open_new: Callable[[SessionEntry], Awaitable[object]]) -> SessionEntry:
        """The entry at this address, selected and ready; built and opened when none is."""
        for entry in self.members:
            if entry.address == address:
                await self.app.select_session(entry.mode)
                await entry.ready(self)
                return entry
        entry = build()
        await open_new(entry)
        return entry

    async def preview(self, path: Path, *, position=None) -> str:
        path = path.expanduser().resolve()
        entry = await self.show(
            path,
            lambda: self.preview_entry(PreviewTab(path)),
            partial(self.open, after=self.app.selected_mode),
        )
        if position is not None:
            view = self.app.workspace_sessions.views[entry.mode]
            await view.preview.reveal(position)
        return entry.mode

    async def return_from(self, mode: str) -> None:
        if entry := self.get(mode):
            await entry.return_to(self)

    @property
    def tabs(self) -> tuple[OpenTab, ...]:
        observed = self.app.coordination_access.observation
        return self.app.tab_order.project(observed.tabs(self))

    def tab_menu(self, mode_name: str) -> tuple[MenuEntry, ...]:
        """What a right-click or a held finger on an open tab offers, in every frontend: move
        it past the open tab beside it, or close it. A move counts its steps in the shared
        order, which also holds saved tabs this window has not opened, as a dragged tab's does."""
        tabs = self.tabs
        modes = [tab.mode_name for tab in tabs]
        if mode_name not in modes:
            return ()
        index, order = modes.index(mode_name), self.app.tab_order.names
        here = order.index(tabs[index].identity)
        publish = self.events.publish
        entries = [
            MenuEntry(label, partial(publish, session_requests.SessionMove(
                mode_name, order.index(tabs[beside].identity) - here)))
            for label, beside in (("Move left", index - 1), ("Move right", index + 1))
            if 0 <= beside < len(tabs)
        ]
        entries.append(MenuEntry("Close tab", partial(publish, session_requests.SessionClose(mode_name))))
        return tuple(entries)

    @property
    def tab_modes(self) -> tuple[str, ...]:
        """The open tabs' modes in tab order. A tab's mode is its identity's, so this reads no
        tab's label: `tabs` projects every label from the observed references."""
        open_identities = {entry.identity for entry in self.members}
        return tuple(identity.mode_name for identity in self.app.tab_order.names if identity in open_identities)

    async def close(self, mode: str) -> None:
        await self.close_many((mode,))

    async def close_many(self, modes: tuple[str, ...]) -> None:
        await self.finish(self.detach(modes))

    def detach(self, modes: tuple[str, ...]) -> Detached:
        entries = tuple(
            entry for mode in modes if (entry := self.get(mode)) is not None
        )
        if not entries:
            return Detached((), ())
        closing = tuple(
            member
            for member in self.members
            if any(member.depends_on(entry.mode) for entry in entries)
        )
        returning = next(
            (member for member in closing if member.mode == self.app.selected_mode),
            None,
        )
        for member in closing:
            member.forget(self)
        views = []
        returning_view = None
        for member in closing:
            group = self.entries[member.owner_mode]
            del group[member.mode]
            if not group:
                del self.entries[member.owner_mode]
            if view := self.app.workspace_sessions.detach(member.mode):
                views.append(view)
                if member is returning:
                    returning_view = view
        self.publish()
        # The one place the selected tab's closing is decoded; consumers ask the member.
        if returning is None:
            return Detached(closing, tuple(views))
        if returning_view is None:
            return DetachedSelected(closing, tuple(views), returning)
        return DetachedSelectedView(closing, tuple(views), returning, returning_view)

    async def finish(self, detached: Detached) -> None:
        if not detached.members:
            return
        try:
            await self.app.tab_order.close({member.identity for member in detached.members})
            await detached.retire_returning_view()
            await detached.return_from(self)
        finally:
            await self.finish_views(detached)

    async def finish_views(self, detached: Detached) -> None:
        if len(detached.views) <= 1:
            for view in detached.views:
                await self.app.workspace_sessions.finish(view)
            return
        await asyncio.gather(*(self.app.workspace_sessions.finish(view) for view in detached.views))

    def detach_all(self) -> Detached:
        return self.detach(tuple(member.mode for member in self.members))

    async def close_views(self) -> None:
        """Close every open view, keeping the tabs saved, as an application exit leaves them."""
        await self.finish_views(self.detach_all())

    async def leave_bus(self) -> None:
        """Close every open view, keeping the tabs: they stay saved under the Core being
        left, as an application exit leaves them, and the home view shows meanwhile."""
        detached = self.detach_all()
        try:
            await detached.retire_returning_view()
            await self.app.select_session(self.app.tab_order.home)
        finally:
            await self.finish_views(detached)

    def observed(self, event: core_events.CoordinationObserved) -> None:
        # Views on the observed root retire through the observation service
        # (views_retired). Views on another root are read here, only when a
        # registration or channel changed.
        observed = self.app.coordination_access.observation.observed()
        if not any(
            not observed.observes(owner)
            for member in self.members
            for owner, _ in (
                *member.original_threads(self),
                *member.original_channels(),
            )
        ):
            return
        revision = event.revision
        if not revision.changed_since(RegistrationsView(), self._retired_at):
            return
        self._retired_at = revision
        # The registry read takes hundreds of milliseconds; awaiting it here held
        # every input queued behind the App's message pump. One pass runs at a
        # time and observations arriving during it fold into one more pass.
        self._retire_requested = True
        if self._retire_task is None or self._retire_task.done():
            self._retire_task = asyncio.create_task(self._retire_requested_views())

    async def _retire_requested_views(self) -> None:
        while self._retire_requested:
            self._retire_requested = False
            await self.retire_missing()

    async def retire_missing(self) -> None:

        # Borrow each open entry, including hidden views. Core decides
        # which of their sources no longer exist; Toad only closes the views.
        originals = tuple(
            (member, member.original_threads(self), member.original_channels())
            for member in self.members
        )
        asked: dict[str, tuple[set, set]] = {}
        # The observation service retires views on its own root.
        observed = self.app.coordination_access.observation.observed()
        for _member, threads, channels in originals:
            for root, identity in threads:
                if not observed.observes(root):
                    asked.setdefault(root, (set(), set()))[0].add(identity)
            for root, target in channels:
                if not observed.observes(root):
                    asked.setdefault(root, (set(), set()))[1].add(target)
        if not asked:
            return

        def read():
            answers = {}
            for root, (threads, channels) in asked.items():
                try:
                    serving = self.app.coordination_access.observing(root)
                    retired = serving.core.call(CommsRetiredViewsTool(
                        threads=frozenset(threads), channels=frozenset(channels)))
                except RouteChangedError:
                    continue  # The next observation reads the replacement route.
                answers[root] = serving, retired
            return answers

        answers = await self.app.preparation.run_thread(read)
        # An observation replaced while the read joined revokes its answer.
        observed = self.app.coordination_access.observation.observed()
        retired = {
            root: answer
            for root, (serving, answer) in answers.items()
            if serving is observed
        }
        removed = tuple(
            member.mode
            for member, threads, channels in originals
            if self.get(member.mode) is member
            and (
                any(
                    root in retired and identity in retired[root].threads
                    for root, identity in threads
                )
                or any(
                    root in retired and target in retired[root].channels
                    for root, target in channels
                )
            )
        )
        await self.close_many(removed)
