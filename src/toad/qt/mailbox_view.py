"""Qt's post-bind mailbox view.

Replaces `QtOpeningSessionView` after `ThreadNavigation.bind` has supplied the
real thread identity + load plan. Mirrors the lifecycle `MainScreen` (Textual)
has after its `.use_mailbox()` + `prepared.bind(view)` land: the view carries
project + thread identity + the presentation's load plan, satisfies the
SessionScope / Qt-page surface, and renders the thread's transcript.

Transcript machinery (`QtHistoryWindow` + `TranscriptPresentation` +
`QtTranscriptHistory` and the rows under it) are inherited from
`QtThreadView` — the same shared base `QtAcpSessionView` uses so the two
thread-bound views share one implementation of the transcript stack, not
two. The mailbox-specific pieces (identity, `use_mailbox`, `apply_native_load_plan`,
NoAgent binding default) stay here.
"""

from __future__ import annotations

import asyncio

from agent_comms.messaging.revision_views import RegistrationsView
from agent_comms.presentation import NoRevision, ReadState
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.registry.agent_settings_wire import SettingsScopeContext
from PySide6.QtCore import Qt

from toad.client.session_disposition import UnopenedSessionDisposition
from toad.client.session_sources import BoundSources
from toad.qt.composer import MailboxComposer
from toad.no_worker import UnitTask
from toad.qt.thread_view import QtThreadView
from toad.thread_identity import NoThreadIdentity, ThreadIdentity


class QtMailboxView(QtThreadView, BoundSources):
    """Qt bound view for a thread opened through `thread_navigation.open`.

    Inherits `BoundSources` (a `SessionScope`) for its toolkit-neutral defaults (`bound_agent -> None`,
    `thread_identity -> NoThreadIdentity`, etc.) — `QtThreadView` itself does not
    carry SessionScope because `QtAcpSessionView` provides those defaults through
    `ObservedAgentBinding` instead; both arrangements leave the view with a usable
    `bound_agent` / `thread_identity` / etc. that generic sidebar panels
    (`QtPlan.bind`, `QtCategoryFilter.present`) read.

    Constructed from the `ThreadOpening`'s request/origin/prepared tuple by
    `QtToadApp.replace_opening_view`. The opening placeholder is swapped out
    of `QtWorkspaceViews.pages` and this view takes its mode slot, so
    `prepared.bind(view)` + `session_navigation.bind_opened(view, ...)` +
    `view._prepare_content()` + `view.wait_content_ready()` all run against
    the bound-state view rather than the opening placeholder.

    Shares the transcript stack with `QtAcpSessionView` through `QtThreadView`.
    """


    def __init__(self, app, project: Checkout, thread_incarnation: ThreadIncarnation, root: str,
                 *, settings_context: SettingsScopeContext = SettingsScopeContext.global_only()) -> None:
        self.settings_parent_context = settings_context
        super().__init__()
        # The app first: changing the window flags hides the widget, and the hide answers
        # through `QtHistoryNotifications.hideEvent`, which reads it.
        self.app = app
        self.setWindowFlags(Qt.WindowType.Widget)
        self._project = project
        self.thread_incarnation = thread_incarnation
        self.root = root
        # `QtWorkspaceViews.swap_page` copies the opening view's mode across so
        # workspace lookups stay consistent through the swap; keep an empty default
        # until the swap sets it.
        self.id = ""
        # The navigation result already owns the real identity.  History construction reads
        # it to choose ``UnreadTranscript``; pretending to be unbound until ``bind_opened``
        # made the empty page look already published and no first-page read was scheduled.
        self._identity: ThreadIdentity | NoThreadIdentity = ThreadIdentity(thread_incarnation, root)
        self._lay_out_thread(app, thread_incarnation.name, thread_incarnation)
        # Qt's mailbox view never hosts a local ACP agent: its composer and submission path
        # always send through Core's inbox, including when opened on a local desktop bus
        # where `NativeThreadNavigation.bind` calls `apply_native_load_plan`.
        self.operational_sources = self.mailbox_sources()
        self._status_revision: ReadState = NoRevision()
        self._status_scope: object = None
        self._status_task: UnitTask | None = None

    def composer_class(self) -> type[MailboxComposer]:
        """Textual's `MailboxSessionSources.prompt`: a `MailboxPrompt`."""
        return MailboxComposer

    @property
    def composer_label(self) -> str:
        return self.app.coordination_access.observation.known_thread_name(
            self.root, self.thread_incarnation
        )

    @property
    def cancel_target(self) -> ThreadIncarnation | None:
        return self.thread_incarnation

    def present_thread_status(self) -> None:
        """A CLI thread shows Core's configuration answer, coalesced single-flight and
        re-read only when the thread scope or `RegistrationsView` actually changed.
        Waits until the first transcript publication mounts activity so configuration
        metadata never sits ahead of the initial transcript page read."""
        if not self._activity_mounted:
            return
        scope = self.thread_scope
        revision = self.app.coordination_access.revision
        if (
            scope == self._status_scope
            and not revision.changed_since(RegistrationsView(), self._status_revision)
        ):
            return
        self._status_scope = scope
        self._status_revision = revision
        label = self.composer_label
        self.on_composer("label", lambda composer: composer.labelled(label))
        if self._status_task is not None and not self._status_task.done():
            return
        self._status_task = asyncio.ensure_future(self._run_mailbox_status())

    async def _run_mailbox_status(self) -> None:
        while self.is_attached:
            scope = self._status_scope
            revision = self._status_revision
            await self.thread_scope.show_mailbox_status(self, self.app.coordination_access)
            if self._status_scope == scope and self._status_revision == revision:
                return

    # ---- SessionScope identity ----

    @property
    def session_disposition(self):
        """`session_entry.thread_row` reads this via `source.session_disposition`;
        on Textual `MainScreen.session_disposition` returns
        `self.presentation.operational_binding.session_disposition`. Without a
        bound operational binding yet, mirror `AgentBinding`'s placeholder
        (`UnopenedSessionDisposition`) so row presentation runs cleanly."""
        return UnopenedSessionDisposition()

    # ---- session_navigation.bind_opened hooks ----

    def bind_project(self, project: Checkout) -> None:
        """`session_navigation.bind_opened` calls `view.bind_project(project)`;
        mirrors `MainScreen.bind_project` at `screens/main.py:520`."""
        super().bind_project(project)
        if self.app.thread_pane._view is self:
            self.app.thread_pane.show_project(project.path)

    def bind_thread(self, owner, root: str) -> None:
        """`session_navigation.bind_opened` calls `view.bind_thread(owner, root)`;
        mirrors `MainScreen.bind_thread` at `screens/main.py:386`, builds the
        `ThreadIdentity(owner, root)` that `thread_identity` then returns.

        Skips duplicate rebinding when the view already holds the same identity."""
        identity = ThreadIdentity(owner, root)
        if identity == self._identity:
            return
        with self.rebind_configuration():
            self._identity = identity
            if self._activity_mounted:
                self.refresh_thread_status()
                self.present_thread_status()

    # ---- ThreadNavigation.bind hooks ----

    def use_mailbox(self) -> None:
        """`ThreadNavigation.bind(screen)` calls `screen.use_mailbox()`; Textual
        toggles MainScreen's content-mode here. Qt's mailbox view is permanently
        in mailbox mode; nothing to flip."""

    # ---- Content lifecycle ----

    async def _prepare_content(self) -> None:
        """Publish the first selected frame after navigation has bound this view.

        The opening placeholder may already be selected when it is replaced,
        but replacing the widget is not a visibility transition for the new
        conversation: at that point `ThreadNavigator.mount` has not yet called
        `prepared.bind` or `bind_opened`.  Publishing there sent the first
        reload to an unbound transcript and left saved history unread until a
        later message happened to refresh it.  This hook runs after both binds,
        so the same `shown` transition used by later tab selections owns the
        initial publication too.
        """
        if self.app.workspace_sessions.owns(self):
            self.shown(self.app)

    # ---- SessionScope lifecycle ----

    def belongs_to_wire(self, root) -> bool:
        return self.root == str(root)

    def opening_failed(self, error: Exception) -> None:
        """If the opening path somehow fails AFTER the swap, surface the error
        on the identity line so the user sees why nothing loaded. Normally the
        opening placeholder absorbs this before the swap happens; this is
        defense in depth."""
        self.identity_line.setText(
            f"Mailbox {self.thread_incarnation.name} failed: {error}"
        )
        self.app.show_error(error, "Mailbox open failed")
