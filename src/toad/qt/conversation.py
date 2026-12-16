"""The Qt conversation: what Textual's `Conversation` is, for every Qt tab's view.

Textual draws a thread's conversation and a channel's with one `Conversation`; its channel
view `CommsChatView` overrides only where the wire differs. Qt's views inherit this the
same way: `QtThreadView` adds the transcript a thread publishes through `BoundView`, and
`ConversationView` the wire history a channel or direct message reads. Everything they
both are lives here once: the thread-binding chain (`ThreadBindingDispatch`,
`ConversationThreadReadMixin`, `TranscriptView`), the rows every prompt stack has (the
flash and the activity sweep), the submissions the composer sends through, and the slash
commands it offers.
"""
from __future__ import annotations

from abc import abstractmethod
import asyncio
import inspect
from collections.abc import Awaitable, Callable
from typing import cast

from functools import partial

import shiboken6
from metaclass_registry.declared_family import DeclaredFamily
from textual.content import Content
from agent_comms.nominal.field_codec import ReportedError
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.registry.thread_presentation import NoThreadPresentation, ThreadPresentation
from agent_comms.transport.runtime_requests import CancelRuntimeRequest
from agent_comms.transport.tools.sidebar import CommsOwnerRequestTool
from agent_comms.ui_model.message_category import all_categories
from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QSize, Qt, QTimer
from PySide6.QtWidgets import QBoxLayout, QWidget
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.agent_binding import AgentConnection, NoAgentConnection
from toad.agent_turn_events import AgentTurnEvents
from toad.answer import Ask
from toad.client.agent_bound import AgentBoundConversation
from toad.client.bus_submission import ConversationSubmission, SubmissionView
from toad.client.composer_host import ComposerHost
from toad.client.history_notifications import HistoryNotifications, SourceNotifications
from toad.qt.metrics import UiGap
from toad.qt.qt_types import single_shot_timer
from toad.no_worker import NoTask
from toad.client.category_selection import CategorySelection
from toad.client.composer_pool import ComposerDraft
from toad.client.conversation_session_binding import ConversationThreadReadMixin
from functools import cached_property
from toad.navigation_context import NavigationOwner
from toad.publication_work import TaskPublicationWork
from toad.client.line_blocks import LineLink
from toad.client.observed_field import ObservedField
from toad.client.prompt_composer import ComposerStatus
from toad.client.session_sources import SessionSources, SourcedConversation
from toad.client.thread_binding_dispatch import ThreadBindingDispatch
from toad.command_catalog import CommandRead, ReadsCommandCatalog
from toad.commit_claims import StartedInputClaim
from toad.conversation_comms_handlers import ConversationCommsHandlers
from toad.conversation_submission import ConversationSubmissions
from toad.conversation_turn import ConversationTurn
from toad.history_jump import JumpsHistory, JumpsToLatest
from toad.menus import MenuCommand, MenuConversation
from toad.qt.composer import Composer
from toad.qt.core_events import QtCoreObserver
from toad.qt.history import QtHistoryWindow
from toad.qt.live_turn import QtLiveBlock, QtResponseBlock, QtThoughtBlock, QtUserInputBlock
from toad.qt.menu import QtMenu
from toad.qt.page import Page
from toad.qt.goal import QtGoalBar
from toad.qt.prompt_stack import QtFlash
from toad.client.view_layout import Column, LayoutFollower
from toad.qt.overlay_scrollbar import OverlayScrollBar
from toad.qt.view_settings import capability_widgets
from toad.sourced_state import SourcedState
from toad.status_thread import WorkingStatusOwner
from toad.transcript_publication import TranscriptPresentation
from toad.turn_presentation import TurnPresentation
from toad.live_output import LiveOutput
from toad.view_actions import ViewAction
from toad.client import platform as toad_platform
from toad.transcript_scope import TranscriptView
from toad.qt.workspace_frame import QtWorkspaceHosted


class DeferredQtSurface(
    DeclaredFamily,
    affix="DeferredQtSurface",
    discovery_package="toad.qt.agent_surface",
):
    """Live ACP surface factory discovered only when an ACP agent binds to a Qt view."""

    @classmethod
    def active(cls) -> type[DeferredQtSurface]:
        surface, = cls.members_with(cls)
        return surface

    @classmethod
    @abstractmethod
    def surface(cls, view: QtConversation, events) -> object: ...

    @classmethod
    @abstractmethod
    def subscribe(cls, view: QtConversation, events) -> object: ...


class ComposerPlaceholder(QWidget):
    """A view's composer until it is built (`QtConversation.reserve_composer`): as tall as
    that kind's composer last was, so nothing moves when it arrives. A tap on it builds the
    composer at once and hands it focus; on Android (`auto_focus_composer = False`), implicit
    focus transfers during tab switches never mount or raise the keyboard."""

    def __init__(self, view: QtConversation, height: int) -> None:
        super().__init__()
        self.view = view
        self.setFixedHeight(height)
        self.setFocusPolicy(
            Qt.FocusPolicy.StrongFocus
            if toad_platform.host.auto_focus_composer
            else Qt.FocusPolicy.ClickFocus
        )

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        self.view.mount_composer(focus=True)

    def focusInEvent(self, event) -> None:  # type: ignore[override]
        if toad_platform.host.auto_focus_composer or event.reason() == Qt.FocusReason.MouseFocusReason:
            self.view.mount_composer(focus=True)


class QtConversation(
    ConversationCommsHandlers,
    AgentTurnEvents,
    LayoutFollower,
    Column,
    CategorySelection,
    WorkingStatusOwner,
    ComposerStatus,
    AgentBoundConversation,
    ConversationThreadReadMixin,
    ThreadBindingDispatch,
    TranscriptView,
    QtCoreObserver,
    SourcedConversation,
    SubmissionView,
    Page,
    QtWorkspaceHosted,
    ReadsCommandCatalog,
    ComposerHost,
    HistoryNotifications,
    MenuConversation,
    TurnPresentation,
    JumpsHistory,
    QWidget,
    metaclass=PyQtWidgetMeta,
):
    """Textual's `Conversation` on Qt. A subclass assigns `self.app`, calls
    `_setup_conversation(app)`, then builds its history and lays out its rows: the window
    (`messages`), the flash (`feedback`), its composer and
    the observing rows under the transcript (`activity`)."""

    model_history_scope = ""
    """No agent of its own chose a model here; a view with one (`QtAcpSessionView`) names it."""

    read_configuration_state: SourcedState
    _applied_layout_key: tuple | None = None
    notification_work = NoTask()
    _notifications_timer: QTimer | None = None

    def on_agent_binding_change(
        self, callback: Callable[[AgentConnection, AgentConnection], None]
    ) -> Callable[[], None]:
        """Register a watcher fired on every agent-binding change; returns an unregister."""
        return type(self).agent_binding.watch(self, callback)

    def draws_user_message(self, reference) -> bool:
        return self.message_history.draws(reference)

    def record_input(self, text: str) -> None:
        """The Qt composer recalls no earlier input, so there is no history to keep."""

    def run_submission(self, send: Callable[[], Awaitable[None]]) -> None:
        self.app.run_operation(ConversationSubmission, send)

    def notification_targets(self) -> tuple[SourceNotifications, ...]:
        return (self.message_history,)

    @property
    def can_draw_on_screen(self) -> bool:
        return self.message_history.can_draw_on_screen

    @property
    def notification_root(self) -> str:
        return self.coordination_root or str(self.app.source().root)

    def subscribe_notifications(self, references) -> bool:
        access = self.app.coordination_access
        if references:
            return access.observation.observed().subscribe_notifications(
                self, partial(self.notification_read_for_root, references))
        return access.stop_notifications(self)

    def report_queue_evidence(self) -> None:
        if self.submissions.queue_evidence is not None or self.submissions.active:
            self.submissions.publish_pending()

    def run_notification_work(self, work: Awaitable[None]) -> None:
        self.notification_work.cancel()
        self.notification_work = asyncio.ensure_future(work)

    def check_notifications_after_refresh(self) -> None:
        timer = self._notifications_timer
        if timer is None:
            timer = single_shot_timer(self.check_notifications, parent=self)
            self._notifications_timer = timer
        if not timer.isActive():
            timer.start()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        super().hideEvent(event)
        self.stop_history_notifications()

    @property
    def settings(self):
        return self.read_configuration_state.fields

    def settings_widgets(self, widget_type):
        return capability_widgets(self, widget_type)

    def apply_layout_preferences(self, *, force: bool = False) -> None:
        """The conversation takes the column's width (all of it with the column off), set
        where the column alignment puts it; the transcript's scrollbar takes the setting's
        cells beside the text, and draws its `overlay` cells over the text while it moves."""
        ui = self.settings.ui
        cell = self.fontMetrics().averageCharWidth()
        width = self.width()
        cells = self.column_cells(ui)
        native_width = self.scrollbar_cells(ui) * cell
        overlay_width = ui.scrollbar.overlay * cell
        layout_key = (width, cell, cells, ui.column_alignment, native_width, overlay_width)
        if not force and self._applied_layout_key == layout_key:
            return
        self._applied_layout_key = layout_key
        column = width if cells is None else min(width, cells * cell)
        left = self.column_offset(ui.column_alignment, width - column)
        margins = self.layout().contentsMargins()
        target_margins = (left, margins.top(), width - column - left, margins.bottom())
        if (margins.left(), margins.top(), margins.right(), margins.bottom()) != target_margins:
            self.layout().setContentsMargins(*target_margins)
        bar = self.messages.verticalScrollBar()
        if native_width > 0:
            if self.messages.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOn:
                self.messages.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            if bar.width() != native_width or bar.minimumWidth() != native_width:
                bar.setFixedWidth(native_width)
        else:
            if self.messages.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff:
                self.messages.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.messages._overlay_scrollbar = OverlayScrollBar.follow(  # type: ignore[assignment]
            self.messages, self.messages.animation_clock, self.messages.rows.app_renderer,
            overlay_width, watch_geometry=False)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.check_notifications_after_refresh()
        width = self.width()
        cell = self.fontMetrics().averageCharWidth()
        applied = self._applied_layout_key
        if applied is None or applied[:2] != (width, cell):
            self.apply_layout_preferences()
            self.messages.apply_buffer_viewports()

    @cached_property
    def _publications(self) -> set[TaskPublicationWork]:
        return set()

    def on_native_pump(self) -> bool:
        return False

    async def native_applied(self) -> bool:
        applied = asyncio.get_running_loop().create_future()
        def _resolve() -> None:
            if not applied.done():
                applied.set_result(None)
        if not self.call_later(_resolve):
            return False
        await applied
        return self.is_attached

    def start_publication(self, task: Callable[[], Awaitable[object]], *, exclusive: bool) -> TaskPublicationWork:
        if exclusive:
            for running in tuple(self._publications):
                if running.exclusive:
                    running.cancel()
        work = TaskPublicationWork(asyncio.ensure_future(task()), exclusive)
        self._publications.add(work)
        work.task.add_done_callback(lambda _task: self._publications.discard(work))
        return work

    def cancel_publications(self) -> tuple[TaskPublicationWork, ...]:
        running = tuple(self._publications)
        for work in running:
            work.cancel()
        return running

    def current_publication(self) -> object:
        return asyncio.current_task()

    def join_completion(self, completion: object) -> None:
        task = asyncio.ensure_future(cast(Awaitable[object], completion))
        task.add_done_callback(self._completion_done)

    def _completion_done(self, task: asyncio.Task) -> None:
        if task.cancelled() or not self.is_attached:
            return
        if (error := task.exception()) is not None:
            self.app.show_error(cast(Exception, error), "Transcript coverage failed")

    @cached_property
    def _workers(self) -> dict[str, asyncio.Task]:
        return {}

    def run_worker(self, work: Callable[[], Awaitable[object]], *, group: str, exclusive: bool = False) -> asyncio.Task:
        if exclusive and (running := self._workers.get(group)) is not None:
            running.cancel()
        task = asyncio.ensure_future(work())
        self._workers[group] = task
        task.add_done_callback(partial(self.worker_finished, group))
        return task

    def worker_finished(self, group: str, task: asyncio.Task) -> None:
        if self._workers.get(group) is task:
            del self._workers[group]
        if not task.cancelled() and (error := task.exception()) is not None:
            self.app.show_error(cast(Exception, error), f"{group.capitalize()} failed")

    def workspace_navigation_owner(self, views):
        """A conversation tab navigates as its view (`ConversationView` and `QtThreadView`
        are `NavigationOwner`s, as Textual's views are)."""
        return self

    agent_binding: ObservedField[AgentConnection] = ObservedField(NoAgentConnection())
    thread_presentation: ThreadPresentation = NoThreadPresentation()
    """The agent thread's latest settled presentation."""
    _unpublished_presentation: ThreadPresentation = NoThreadPresentation()
    """An observed presentation whose transcript refresh waits for this view to be shown."""
    composer: Composer | None = None
    """Textual's prompt, built just after the view's history first paints
    (`reserve_composer`); None until then."""
    composer_heights: dict[type, int] = {}
    """Each view kind's composer height when it was last built: the placeholder's height, so
    nothing moves when the composer arrives. Shared by every view of the kind."""
    _composer_reserved: tuple | None = None
    _composer_slot_spec: tuple | None = None
    activity: tuple[QWidget, ...]
    """The rows under the transcript that observe Core, each closed with the view."""
    goal_bar: QtGoalBar | None = None
    """Textual's `GoalBar`; `None` for a view with no managed thread or DM peer."""

    def _setup_conversation(self, app) -> None:
        """What `Conversation.compose` makes for every conversation: the window, the
        transcript presentation, the flash, the activity sweep, the block menu and the submissions."""
        self.held_fragment = None
        self.messages = QtHistoryWindow(app.renderer, app.row_pictures, self)
        self.messages.block_menu_requested.connect(self.open_block_menu)
        self.transcript = TranscriptPresentation()
        # The categories this view's history shows (`CategorySelection`); the history reads
        # them through `selected_categories` from its first page.
        self.visible_categories = all_categories()
        self.turns = ConversationTurn(self._turn_changed, lambda: self.agent_binding.presentation.turns)
        # The turn's live streams, as Textual's `Conversation.output`: drawn as rows here.
        self.output = LiveOutput(self)
        # Where input and queue go; the opener swaps in mailbox sources for a CLI thread.
        self.operational_sources = SessionSources()
        self.feedback = QtFlash(app, app.renderer)
        self.submissions = ConversationSubmissions(self)
        # Every conversation answers the workspace's `ViewAction` keys, as Textual's
        # `WorkspaceFrame` does for whichever conversation it shows: each member whose
        # declared capability this view has binds through the shared family loop, so
        # `BackToBottomAction` (Escape) jumps this view's window in a channel, a thread or
        # an agent session alike. A member declared for Textual's workspace DOM is not bound.
        self._view_shortcuts = app.action_keys.bind_family(self, ViewAction, self)

    @property
    def back_to_bottom_windows(self) -> tuple[JumpsToLatest, ...]:
        """The conversation's one history window, if it has scrolled off the tail
        (`JumpsHistory`): `BackToBottomAction.apply(self)` jumps it to its latest row."""
        return (self.messages,) if self.messages.can_jump_to_latest else ()

    # ---- The composer: built once per kind on `WorkspaceComposerPool` and rebound across tabs ----

    @property
    def active_composer(self) -> Composer | None:
        return self.composer

    def viewport_geometry_changed(self) -> None:
        if self.composer is not None:
            self.composer._schedule_fit_height()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self.isVisible():
            self.apply_layout_preferences()
        if event.oldSize().height() != event.size().height():
            self.viewport_geometry_changed()

    def composer_viewport_height(self, window_height: int) -> int:
        """Actual visible page height above any bottom-docked sidebar and keyboard."""
        if self.isVisible() and self.height() > 0:
            return min(window_height, self.height())
        return window_height

    def composer_max_height(self, window_height: int) -> int:
        """Keep the composer and its action buttons inside the conversation page above any
        bottom-docked sidebar and keyboard, leaving a visible history sliver above it."""
        page_h = self.composer_viewport_height(window_height)
        layout = self.layout()
        if layout is None:
            return page_h
        margins = layout.contentsMargins()
        spacing = max(0, layout.spacing())
        other_height = margins.top() + margins.bottom()
        visible_siblings = 0
        for index in range(layout.count()):
            widget = layout.itemAt(index).widget()
            if widget is None or widget.isHidden():
                continue
            if widget is self.composer or widget is self.messages:
                continue
            other_height += min(
                widget.maximumHeight(),
                max(widget.minimumHeight(), widget.sizeHint().height()),
            )
            visible_siblings += 1
        other_height += spacing * (visible_siblings + 1)
        min_history = min(2 * self.fontMetrics().lineSpacing(), page_h // 4)
        return max(1, page_h - other_height - min_history)

    def toast_viewport(self) -> QWidget:
        return self.messages.viewport()

    def workspace_views(self):
        return self.app.workspace_sessions

    def reserve_composer(self, layout: QBoxLayout, build: Callable[[], Composer],
                         mounted: Callable[[Composer], None], *,
                         kind: type[Composer]) -> None:
        """The composer's place in `layout`, held by a placeholder as tall as this kind's
        composer last was. The first tab of a kind builds its composer just after the history
        first paints (keeping `QPlainTextEdit` out of Android's first-frame EGL setup); every
        later tab checks that live composer out of `WorkspaceComposerPool` and rebinds it in
        place without reconstructing its widget tree."""
        placeholder = ComposerPlaceholder(self, self.composer_heights.get(type(self), self.estimated_composer_height()))
        layout.addWidget(placeholder)
        self._composer_slot_spec = (layout, build, mounted, kind)
        self._composer_reserved = (layout, placeholder, build, mounted, kind)
        self.messages.viewport().installEventFilter(self)

    def attach_pooled_composer_if_warm(self) -> None:
        """When this tab is selected and the workspace pool already owns a live composer of
        this kind, rebind and attach it immediately instead of waiting for a paint event."""
        if self.composer is not None or self._composer_reserved is None:
            return
        _, _, _, _, kind = self._composer_reserved
        pool = self.workspace_composer_pool()
        if pool is not None and pool.has(kind):
            self.mount_composer()

    def estimated_composer_height(self) -> int:
        """Before any composer of this kind was built: its editor (one line and the padding
        `Composer.fit_height` gives it) over its info bar (a line and its margin)."""
        line = self.fontMetrics().lineSpacing()
        return (line + 24) + (line + UiGap.tight)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if event.type() == QEvent.Type.Paint and self._composer_reserved is not None:
            if watched is self.messages.viewport():
                watched.removeEventFilter(self)
                QTimer.singleShot(0, self.mount_composer)
        return super().eventFilter(watched, event)

    def _messages_actively_scrolling(self) -> bool:
        return shiboken6.isValid(self.messages) and self.messages.actively_scrolling

    def mount_composer(self, focus: bool = False) -> None:
        """Attach the reserved composer (reusing the workspace pool's live widget when one
        already exists for this kind, else building it once), then replay any updates queued
        meanwhile. Touching the placeholder mounts it at once with focus; passive post-paint
        mounting waits until an active scroll gesture settles."""
        if self._composer_reserved is None or not shiboken6.isValid(self):
            return
        if not focus and self._messages_actively_scrolling():
            self.messages.when_scroll_idle(self.mount_composer)
            return
        reserved, self._composer_reserved = self._composer_reserved, None
        layout, placeholder, build, mounted, kind = reserved
        self.messages.viewport().removeEventFilter(self)
        pool = self.workspace_composer_pool()
        try:
            if pool is not None:
                composer, reused = pool.acquire(kind, self, build)
            else:
                composer, reused = build(), False
        except Exception as error:
            # Keep the placeholder slot resumable instead of stranding a permanently blank box.
            self._composer_reserved = reserved
            if shiboken6.isValid(self) and shiboken6.isValid(self.messages):
                self.messages.viewport().installEventFilter(self)
            self.app.show_error(error, "Composer mount failed")
            return
        if reused:
            composer.setParent(self)
        layout.replaceWidget(placeholder, composer)
        placeholder.deleteLater()
        composer.show()
        self.composer = composer
        mounted(composer)
        self.flush_composer_applies(composer)
        composer.sync_primary_action()
        if focus:
            composer.editor.setFocus(Qt.FocusReason.MouseFocusReason)
        QTimer.singleShot(0, partial(self.remember_composer_height, composer))

    def release_pooled_composer(self, composer: Composer) -> ComposerDraft:
        """Freeze this tab's draft and return `composer` to the workspace pool without
        destroying its widget tree. Parks it hidden under `self.app` so Android never sees a
        parentless top-level window."""
        composer.editor.clearFocus()
        draft = composer.capture_composer_draft()
        spec = self._composer_slot_spec
        if shiboken6.isValid(composer):
            composer.hide()
            if spec is not None and shiboken6.isValid(self):
                layout, build, mounted, kind = spec
                placeholder = ComposerPlaceholder(
                    self, self.composer_heights.get(type(self), self.estimated_composer_height()))
                layout.replaceWidget(composer, placeholder)
                self._composer_reserved = (layout, placeholder, build, mounted, kind)
                self.messages.viewport().installEventFilter(self)
            composer.setParent(self.app)
        self.composer = None
        return draft

    def remember_composer_height(self, composer: Composer) -> None:
        """The height the composer asks for, not the room it was given: a view whose
        transcript is not laid out yet lets it stretch."""
        if shiboken6.isValid(composer):
            self.composer_heights[type(self)] = composer.sizeHint().height()

    def close_core_events(self) -> None:
        """The view's subscriptions end, the rows under the transcript stop observing, and
        a command read in flight is dropped: it would hand its catalog to a deleted
        composer. Reads are exclusive across views, so the one running may be another
        tab's; that composer asks again on its next keystroke (`Composer.refresh_offers`).
        A composer not built yet never will be."""
        self._composer_reserved = None
        self._composer_slot_spec = None
        self.clear_composer_applies()
        super().close_core_events()
        for row in self.activity:
            row.close_activity()
        self.app.cancel_operations(CommandRead)
        self.app.coordination_access.stop_notifications(self)
        self.message_history.retire_source()

    def sync_working(self) -> None:
        """Textual's `Conversation.sync_working`: what shows the one `working()` answer, here the
        view's bar and the composer's Send/Stop primary button, reads it again."""
        self.thread_activity.sync()
        self.on_composer("primary_action", lambda composer: composer.sync_primary_action())

    @property
    def cancel_target(self) -> ThreadIncarnation | None:
        """The bus-managed thread incarnation this conversation can cancel when working."""
        return None

    @property
    def can_cancel_turn(self) -> bool:
        """True when a local ACP turn is cancellable or this view's managed thread exposes a stoppable turn."""
        return self.agent_binding.cancel_allowed(self.turns.owner) or (
            self._observed_cancellable and self.cancel_target is not None
        )

    def cancel_active_turn(self) -> None:
        """Cancel the local ACP turn or send `CancelRuntimeRequest` to the working bus thread."""
        if self.agent_binding.cancel_allowed(self.turns.owner):
            self.run_worker(partial(self.agent_binding.cancel_turn, self), group="cancel")
            return
        target = self.cancel_target
        if target is not None and self._observed_working:
            request = self.thread_activity.stop_request()
            self.run_worker(partial(self._cancel_bus_turn, target, request), group="cancel")

    async def cancel_bound_turn(self, agent) -> None:
        """Cancel the locally attached ACP agent's active turn (`AgentBase.cancel_turn`)."""
        self.feedback.flash("Cancelling agent turn…")
        self.turns.describe("Cancelling…")
        if await agent.cancel():
            self.flash_success("Turn cancelled")
        else:
            self.flash_error("Agent declined to cancel. Please wait.")

    async def _cancel_bus_turn(self, target: ThreadIncarnation, request: CancelRuntimeRequest) -> None:
        """Send `CancelRuntimeRequest` through Core's owner-request tool off the UI thread."""
        self.feedback.flash(f"Stopping {target.name}…")
        try:
            await self.app.preparation.run_thread(
                self.app.coordination_access.open_current().core.call,
                CommsOwnerRequestTool(owner=target, request=request),
            )
        except (OSError, ValueError, RuntimeError, ReportedError) as error:
            self.flash_error(f"Could not stop {target.name}: {error}")
            return
        self.flash_success(f"Stop requested for {target.name}")

    def goal_changed_from(self, publisher: object) -> None:
        """Invalidate this view's goal bar (thread or DM peer) when a GoalChangedUpdate arrives."""
        if self.goal_bar is not None:
            self.goal_bar.goal_observation.invalidate_from(publisher)

    def _turn_changed(self, owner) -> None:
        self.sync_working()

    _thread_status: object = ""

    @property
    def thread_status(self):
        return self._thread_status

    @thread_status.setter
    def thread_status(self, status) -> None:
        self._thread_status = status
        self.sync_status()

    def sync_status(self) -> None:
        """The info bar shows `ComposerStatus.composed_status()`, once the composer exists."""
        self.on_composer("status", lambda composer: composer.show_status(self.composed_status()))

    def present_thread_status(self) -> None:
        """A native agent reports its configuration through ACP (Textual's
        `OperationalSessionSources.thread_presented`); a CLI thread overrides."""

    def apply_bound_agent(self, agent) -> None:
        """A late-bound agent: the status thread and working answer are read again."""
        self.refresh_thread_status()
        self.sync_working()

    def agent_connected(self, agent) -> None:
        """A view with no connect event announces nothing; the ACP view flashes its notice."""

    # ---- The bound agent: its stream, its surface and its questions ----

    @property
    def operational_binding(self) -> AgentConnection:
        """The agent this view runs (`SessionScope.operational_binding`)."""
        return self.agent_binding

    def agent_surface(self, events):
        """The surface the bound agent presents its tools, permissions and terminals on."""
        return DeferredQtSurface.active().surface(self, events)

    def subscribe_agent(self, events):
        """Receive the bound agent's whole stream on Qt's loop, through this view's own
        declared handlers (`AgentTurnEvents` and the view's own)."""
        return DeferredQtSurface.active().subscribe(self, events)

    def publish_core(self, event) -> None:
        """Textual publishes a conversation's own events to its message pump, where its
        screen hears them; a Qt view's own handlers are the only listeners."""
        asyncio.ensure_future(self.dispatch(event))

    def request_permissions(self, request) -> None:
        """Present the request through the agent's surface: it asks in this view's question."""
        self.run_worker(partial(request.present, self), group="permission", exclusive=False)

    def ask(self, options, title: str = "", get_content=None, callback=None) -> Ask:
        """Textual's `Conversation.ask`: the question under the composer lists the options and
        fires `callback(answer)` on a pick. Returns the Ask for its asker to retract."""
        ask = Ask(title, options, get_content, callback)
        self.question.update(ask)
        return ask

    def retract(self, ask: Ask) -> None:
        """The asker withdrew `ask` (answered elsewhere, or its request ended)."""
        self.question.withdraw(ask)

    def open_dialog(self, spec, callback=None) -> None:
        """Show a structured interactive dialog under the composer and invoke `callback(outcome)`."""
        self.interactive_dialog.open_dialog(spec, callback)

    def retract_dialog(self, spec) -> None:
        """Withdraw `spec` if it is still the active dialog."""
        self.interactive_dialog.withdraw_dialog(spec)

    # ---- ComposerHost: where Escape leaves the composer for, the commands offered after a / ----

    def leave_composer(self) -> None:
        """Focus moves to the history window, keeping the draft."""
        self.messages.setFocus()

    def update_slash_commands(self) -> None:
        """The composer asks for the commands it offers after a /."""
        self.app.run_operation(CommandRead, self.read_commands)

    async def read_commands(self) -> None:
        catalog = await self.read_command_catalog()
        self.on_composer("commands", lambda composer: composer.set_commands(catalog.commands))

    def command_navigation(self):
        return self.navigation_context

    # ---- TurnPresentation: the shared turn code's blocks, as history rows ----

    @property
    def shows_live_output(self) -> bool:
        return shiboken6.isValid(self)

    def after_live_output(self, finish) -> None:
        asyncio.get_running_loop().call_soon(lambda: asyncio.ensure_future(finish()))

    async def present_user_input(self, text: str) -> None:
        self.messages.show_live(QtUserInputBlock(self.messages, text))

    async def present_started_user_input(self, started) -> None:
        self.messages.show_live(
            QtUserInputBlock(self.messages, started.text, claim=StartedInputClaim(started))
        )

    def coordination_synced(self) -> None:
        self.sync_status()

    async def present_turn_cancelled(self, feedback: str) -> None:
        await self.present_help_note(f"## Turn cancelled\n\n{feedback}")

    def response_block(self, fragment: str, delivery) -> QtResponseBlock:
        return QtResponseBlock(self.messages, fragment)

    def thought_block(self, fragment: str) -> QtLiveBlock:
        return QtThoughtBlock(self.messages, fragment)

    async def show_live_block(self, block, stream) -> None:
        self.messages.show_live(block)

    async def present_error_note(self, message: str, details: str) -> None:
        heading = Content.from_markup(message).plain if message else ""
        text = " — ".join(part for part in (heading and f"**{heading}**", details.strip()) if part)
        block = QtLiveBlock(self.messages, text)
        block.finished = True
        self.messages.show_live(block)
        self.flash_error(heading or details.strip())

    async def present_help_note(self, markdown: str) -> None:
        block = QtLiveBlock(self.messages, markdown)
        block.finished = True
        self.messages.show_live(block)

    async def present_log_link(self, markdown: str) -> None:
        await self.present_help_note(markdown)

    # ---- The thread-binding chain ----

    def thread_presented(self, presentation: ThreadPresentation) -> None:
        """A settled member owns whether this view has source work to publish, as
        Textual's `Conversation.thread_presented`."""
        self.thread_presentation = presentation
        self.refresh_thread_status()
        self.present_thread_status()
        self.dispatch_sync(presentation)

    # ---- The Qt widget answers ----

    @property
    def window(self) -> QtHistoryWindow:
        """The scroll surface, as Textual's `Conversation.window`. Shadows `QWidget.window`;
        the workspace frame is reached through `QWidget.window(self)` in `screen`."""
        return self.messages

    @property
    def contents(self) -> QtConversation:
        """The view holds its history's notification targets itself."""
        return self

    def call_later(self, callback, *args) -> bool:
        """Textual's `call_later`: after the work already queued, and a coroutine callback
        (a turn's `AgentSubmissionExecution.complete`) is awaited, not dropped."""
        if not self.is_attached:
            return False
        QTimer.singleShot(0, partial(self.called_later, callback, args))
        return True

    def called_later(self, callback, args) -> None:
        if inspect.isawaitable(result := callback(*args)):
            self.run_worker(lambda: result, group="call_later")

    def after_refresh(self, callback) -> None:
        QTimer.singleShot(0, callback)

    @property
    def is_attached(self) -> bool:
        """True until the Qt widget tears down, as Textual's `Widget.is_attached`. A widget
        whose C++ side Qt already deleted is not attached: asking it anything else would
        dereference the freed object."""
        return shiboken6.isValid(self) and (self.isVisible() or self.parent() is not None)

    @property
    def is_leaving(self) -> bool:
        return not self.is_attached

    @property
    def is_current_session(self) -> bool:
        """Whether this view is the one on screen; a hidden tab stashes its presentation
        for its next show."""
        return self.app.workspace_sessions.owns(self)

    # ---- Its tab's settings ----

    def categories_changed(self) -> None:
        self.message_history.apply_filter()

    @property
    def configuration_mode(self):
        return self.mode

    @property
    def project_path(self):
        return self.app.project_dir

    # ---- Block menu — MenuConversation implementation shared by channels, DMs, mailboxes and ACP tabs ----

    def open_block_menu(self, fragment, pressed: QPoint) -> None:
        """The block menu for `fragment`, at `pressed` (the window's coordinates)."""
        self.held_fragment = fragment
        entries = QtMenu.command_entries(
            QtMenu.block_commands(fragment, fragment.block_menu),
            self.app.settings,
            self._run_block_menu_command,
        )
        if entries:
            self.app.offer_entries(entries, QRect(pressed, QSize(1, 1)))

    def _run_block_menu_command(self, command: MenuCommand) -> None:
        result = command.apply(self)
        if asyncio.iscoroutine(result):
            self.app.run_menu_action(lambda: result)

    def accepts_menu_owner(self, owner: QWidget) -> bool:
        return self.held_fragment is not None

    def block_clipboard_text(self) -> str:
        return self.held_fragment.clipboard_text if self.held_fragment is not None else ""

    def block_prompt_text(self) -> str:
        return self.block_clipboard_text()

    @staticmethod
    def type_in_composer(text: str, composer: Composer) -> None:
        composer.editor.textCursor().insertText(text)
        composer.editor.setFocus()

    def maximize_block(self) -> None:
        """Qt has no maximize mode yet; the command is offered but logs a notice."""
        self.app.show_info("Maximize is Textual-only for now", "Block")

    def export_block_to_svg(self) -> None:
        """Qt has no SVG export yet; the command is offered but logs a notice."""
        self.app.show_info("SVG export is Textual-only for now", "Block")

    async def interrupt_shell(self) -> None:
        """No shell blocks render on Qt yet, so interrupt is a no-op here."""

    def open_line_link(self, link: LineLink) -> None:
        """Dispatch the declared `LineLink` through `QtHistoryWindow` (`OpensLineLinks`)."""
        self.messages.dispatch_sync(link)


class QtNavigationConversation(QtConversation, NavigationOwner):
    """A `QtConversation` that also owns workspace navigation (`ConversationView`, `QtThreadView`)."""

