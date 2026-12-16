"""The Qt thread layer: a conversation that shows a bound thread's transcript.

Both `QtAcpSessionView` (live Claude-CLI session) and `QtMailboxView` (saved mailbox thread
opened through `thread_navigation.open`) are a `QtConversation` whose history is a
`QtTranscriptHistory` bound to a `TranscriptPresentation`: the transcript publishes through
`BoundView`, so this layer answers `BoundViewHost`, and under it sit the rows Textual's
`Conversation.compose` mounts for a thread (session status, goal bar, prompt). The channel
tab, `ConversationView`, is the other `QtConversation`: its wire history publishes no
transcript.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Awaitable, Iterable, Iterator, Sequence
from typing import ClassVar

from functools import partial
from agent_comms.execution.transcript_sources import DraftFold
from agent_comms.transcript.transcript_drafts import NoDraft
from metaclass_registry.mro_dispatch import handles
from toad.client.committed_history import CommittedHistoryBase
from toad.client.history_coverage import ReportsCoveredPages
from toad.client.prepared_page import PreparedTranscriptPage, UnreadTranscriptPage
from toad.client.transcript_fragments import (
    FragmentClasses,
    FragmentPlan,
    TranscriptFragment,
)
from toad.core.projection import MroProjection
from toad.qt.history_adapter import QtConversationHistory
from toad.qt.provider_login import QtProviderLoginPresentation

import shiboken6
from PySide6.QtWidgets import QDialog, QVBoxLayout
from metaclass_registry.declared_family import DeclaredFamily
from pyqt_reactive.widgets.fitted_text import ElidedLine
from toad.client.application import ClientApplication
from toad.client.model_selection import ThreadModelPicking, ThreadModelState
from toad.client.session_scope import SessionScope
from toad.client.session_tracker import SessionDetails
from toad.client.view_binding_protocols import BoundViewHost
from toad.transcript_preparation import SavedTranscript
from toad.transcript_scope import TranscriptScope

from agent_comms.projects.checkouts import Checkout
from agent_comms.ui_model.delivery import DeliveryView
from toad.command_catalog import AddressesItsThread
from toad.client.history_pager import HistoryPager
from toad.navigation_target import ThreadViewNavigation
from toad.qt.composer import Composer
from toad.qt.conversation import QtNavigationConversation
from toad.qt.goal import QtGoalBar
from toad.qt.transcript_fragments import QT_FRAGMENT_CLASSES
from toad.qt.composer_strip import OperationalThreadStrip
from toad.qt.prompt_stack import QtInputDeliveryDetails
from toad.qt.interactive_dialog import QtInteractiveDialog
from toad.qt.question import QtQuestion
from toad.transcript_publication import BoundView
from toad.qt.qt_types import vbox


class DraftFragments(MroProjection[tuple[TranscriptFragment, ...]]):
    @handles(DraftFold)
    def draft(self, draft: DraftFold, identity, classes: FragmentClasses) -> tuple[TranscriptFragment, ...]:
        return FragmentPlan.for_draft(draft, identity, classes).fragments()

    @handles(NoDraft)
    def none(self, draft: NoDraft, identity, classes: FragmentClasses) -> tuple[TranscriptFragment, ...]:
        return ()


DRAFT_FRAGMENTS = DraftFragments()


class QtTranscriptHistory(QtConversationHistory, CommittedHistoryBase, ReportsCoveredPages):
    """Qt history for a saved transcript: tool calls, sent messages, Claude chunks and
    bus messages all feed in through `SavedTranscript` so the ACP tab renders what
    Textual's `TranscriptHistory` renders. Same bases, same contracts, same source type;
    only the page-view container (`QtPage`) and renderer differ."""

    fragment_classes = QT_FRAGMENT_CLASSES

    @property
    def undrawn(self) -> bool:
        """Transcript pages carry `TranscriptCursor`, not wire `AfterMessage` cursors;
        match Textual's `TranscriptHistory` (`HistoryPager.undrawn`) so arrival capture
        never calls wire-only `.requires_read()` on `NoNativeTranscriptCursor`."""
        return not self.draws_rows

    @classmethod
    def initial_state(cls, view):
        """Start a bound thread unread, so mounting requests its first saved page.

        ``LiveTranscript`` means a page has already been published and its ``mounted``
        transition deliberately does nothing.  A restored Qt mailbox used that state for
        an empty page, so only a later send's explicit refresh made history appear.
        """
        return view.thread_identity.transcript_state()

    @classmethod
    def empty_page(cls):
        """Transcript pages, not wire pages. Mirrors Textual's
        `TranscriptHistory.empty_page` so the history starts at the right page type."""
        return PreparedTranscriptPage.empty(UnreadTranscriptPage())

    def _initial_page_source(self, prepared, app):
        """Bind a `SavedTranscript` over the view's `TranscriptPresentation`. The loader
        source is `view.transcript`, its pages and their files; the fragment family is
        `QT_FRAGMENT_CLASSES` (Qt-flavored siblings of the canonical neutral family —
        same decode, Qt-flavored rendering, no data duplication)."""
        return SavedTranscript(
            self.view.transcript,
            prepared.page.after,
            app.preparation,
            fragments=self.fragment_classes,
        )


async def settled() -> None:
    """An awaitable for a native change applied at once."""


class DeferredModelPicker(
    DeclaredFamily,
    affix="DeferredModelPicker",
    discovery_package="toad.qt.model_selection",
):
    """Thread model picker dialog factory discovered on first open."""

    @classmethod
    def active(cls) -> type[DeferredModelPicker]:
        picker, = cls.members_with(cls)
        return picker

    @classmethod
    @abstractmethod
    def create_dialog(cls, state: ThreadModelState, scope: str, app: ClientApplication) -> QDialog: ...


class QtThreadView(QtProviderLoginPresentation, 
    AddressesItsThread,
    ThreadModelPicking,
    ThreadViewNavigation,
    QtNavigationConversation,
    BoundViewHost,
):
    """A `QtConversation` showing one bound thread's transcript.

    Subclasses MUST assign `self.app` before calling `self._lay_out_thread(...)`, and
    answer `thread_identity` and `mode`.

    The transcript stack (`message_history` over `transcript`), the `BoundViewHost`
    contract, the column (`_lay_out_thread`: title, transcript, then the thread's rows
    under it) and the transcript scope are owned here, so the two thread-bound views share
    one implementation.
    """

    # ---- Shared contract: the rows Textual's `Conversation.compose` mounts for a thread ----
    #
    # Under the transcript Textual yields `Flash`, then its `PromptStack`: the activity
    # sweep (`throbber_above`), the session-status disclosure (`thread_activity`), the
    # goal bar and the prompt (with its info bar). `_lay_out_thread` builds the Qt sibling
    # of each in that order; until it has, the view has none of them.

    identity_line: ElidedLine | None = None

    def query_ancestor(self, kind: type[SessionScope]) -> SessionScope:
        for ancestor in self.ancestors:
            if isinstance(ancestor, kind):
                return ancestor
        raise LookupError(f"No ancestor of type {kind.__name__} in the Qt parent chain")

    @property
    def ancestors(self) -> Iterator[object]:
        node = self.parent()
        while node is not None:
            yield node
            node = node.parent()
    """The title row every thread view shows at the top of its column."""
    question: QtQuestion | None = None
    interactive_dialog: QtInteractiveDialog | None = None
    _model_dialog: QDialog | None = None

    _project: Checkout
    """The project this thread is opened in; `QtConversation` answers the app's."""

    def view_project(self) -> Checkout:
        return self._project

    @property
    def project_path(self) -> Checkout:
        return self._project

    def bind_project(self, project: Checkout) -> None:
        """`session_navigation.bind_opened` rebinds the project the thread opened in."""
        if project != self._project:
            with self.rebind_configuration():
                self._project = project

    def open_model_picker(self, state: ThreadModelState):
        """Qt's picker over Core's state for this thread: one dialog at a time."""
        if self._model_dialog is not None and shiboken6.isValid(self._model_dialog):
            self._model_dialog.raise_()
            self._model_dialog.activateWindow()
            return self._model_dialog.selection
        dialog = DeferredModelPicker.active().create_dialog(state, self.model_history_scope, self.app)
        self._model_dialog = dialog
        dialog.finished.connect(self._model_dialog_finished)
        dialog.open_picker()
        return dialog.selection

    @property
    def login_host(self):
        return self.app

    def _model_dialog_finished(self, result: int) -> None:
        dialog, self._model_dialog = self._model_dialog, None
        if dialog is None:
            return
        picked = dialog.picked
        dialog.deleteLater()
        if result == int(QDialog.DialogCode.Accepted) and picked is not None and shiboken6.isValid(self):
            self.run_worker(partial(self.apply_thread_model_choice, picked), group="model")

    @abstractmethod
    def composer_class(self) -> type[Composer]:
        """The composer this view kind mounts (Textual's `operational_sources.prompt`)."""

    @property
    @abstractmethod
    def composer_label(self) -> str:
        """What the composer's placeholder names."""

    def inspect_session(self) -> None:
        """Textual's `Conversation.inspect_session`: the session details over the view, the
        overview from the status row."""
        QtInputDeliveryDetails(
            self, self.app.renderer, self.thread_activity.overview(), DeliveryView()).open()

    def _lay_out_thread(self, app: ClientApplication, title: str, incarnation) -> None:
        """Build the view's column: `title` centred over the transcript, and under it the
        rows of `_setup_prompt_stack` for `incarnation` (None for a view with no managed
        thread, which has no goal bar). Call from the subclass `__init__` after
        `super().__init__()` and after assigning `self.app`."""
        self._activity_mounted = False
        self._setup_transcript(app)
        # Keep `identity_line` as a hidden model label (tabs and the sidebar toggle bar
        # already show the DM/thread name, so rendering a top header row wastes phone height).
        self.identity_line = ElidedLine(title)
        self.identity_line.setParent(self)
        self.identity_line.hide()
        layout = vbox(self)
        layout.addWidget(self.messages, 1)
        # Under the transcript, Textual's order: flash, sweep, status, goal, prompt.
        self._setup_prompt_stack(app, layout, incarnation)

    def transcript_scope(self) -> TranscriptScope:
        """The transcript scope this view is bound to: its thread identity owns it.
        `BoundView.thread_scope` reads it on bind to observe the thread."""
        return self.thread_identity.transcript_scope()

    def _setup_transcript(self, app: ClientApplication) -> None:
        """Build the conversation and its transcript stack, as `_lay_out_thread` does first.

        `TranscriptPresentation` (made by `_setup_conversation`) comes before
        `QtTranscriptHistory`: the history reads `view.transcript.get_transcript_page`
        during construction to build its `SavedTranscript`.
        """
        self._setup_conversation(app)
        # `NativeSessionEntry.__call__` writes this on tabs that go through the
        # entry; mailbox opens through `replace_opening_view` instead.
        self.session_details: SessionDetails | None = None
        # `QtTranscriptHistory` mirrors Textual's `TranscriptHistory` — same
        # `CommittedHistoryBase` + `ReportsCoveredPages` bases, same `SavedTranscript`
        # source over `view.transcript.get_transcript_page`, same page type
        # (`PreparedTranscriptPage`). Tool calls, sent messages, Claude chunks and
        # context events all feed in through this one source.
        self.message_history = QtTranscriptHistory(self.messages, self, app)

    def _mount_transcript(self) -> None:
        """Bind the transcript once and mount its history, in Textual's mount order:
        `Conversation.on_mount` binds, then `TranscriptHistory.on_mount` observes the source
        and lets the history's state schedule its first page through `BoundView`.

        The selected-page lifecycle calls this after navigation has attached the Qt widget
        and bound a mailbox identity.  The binding itself is the mounted-state authority:
        restored selections do not mount a second history."""
        if self.transcript.binding.matches(self):
            return
        if not self.is_attached:
            return
        self.transcript.bind(self)
        self.attach_history(self.message_history)

    def _ensure_activity_mounted(self) -> None:
        """Mount secondary thread-strip observers (`BranchObservation`, `QtGoalBar`,
        mailbox status) once the first transcript publication has landed (or immediately
        when an ACP agent activates), so status/branch RPCs never sit ahead of the first
        transcript page in Core's read queue."""
        if self._activity_mounted or not self.is_attached:
            return
        self._activity_mounted = True
        for row in self.activity:
            row.mount()
        self.refresh_thread_status()
        self.present_thread_status()

    def activate_selected_thread(self) -> None:
        """Activate state specific to a selected thread kind.

        A mailbox has no native agent to attach.  The ACP member overrides this one
        difference; mounting, refreshing and publishing remain one inherited lifecycle.
        """

    def shown(self, window) -> None:
        """Attach and publish the selected thread through one nominal lifecycle.

        A zero-delay timer cannot represent attachment: on Android it could run before the
        restored widget had a parent, return, and leave history blank until a later message
        caused another publication.  Page selection is the actual attachment boundary.
        """
        self.attach_pooled_composer_if_warm()
        self._mount_transcript()
        self.activate_selected_thread()
        self.reload()
        self.publish_selected_thread()

    def _setup_prompt_stack(self, app: ClientApplication, layout: QVBoxLayout, incarnation) -> None:
        """Mount, under the transcript, the rows Textual's `Conversation.compose` yields
        after its window, in its order: flash, session status, goal bar, prompt. The session status is the thread's
        bar, whose name waves while the view works, so there is no sweep row.

        The composer is built once the transcript has painted (`reserve_composer`); its
        slot is reserved here so it lands in order, with the question under it."""
        self.thread_activity = OperationalThreadStrip(self)
        self.goal_bar = None if incarnation is None else QtGoalBar(
            app, app.renderer, incarnation, root=self.coordination_root
        )
        self.activity = tuple(row for row in (self.thread_activity, self.thread_activity.search, self.goal_bar)
                              if row is not None)
        self._composer_slot = QVBoxLayout()
        self._composer_slot.setContentsMargins(0, 0, 0, 0)
        for row in (self.feedback, *self.activity):
            layout.addWidget(row)
        layout.addLayout(self._composer_slot)
        self.reserve_composer(self._composer_slot, lambda: self.composer_class()(self, app.renderer),
                              partial(self._composer_mounted, app), kind=self.composer_class())

    def _composer_mounted(self, app: ClientApplication, composer: Composer) -> None:
        # Under the composer, as on a channel: the question an agent asks (a permission, a
        # confirmation), hidden until asked. Built once so re-attaching a pooled composer
        # reuses the existing controls.
        if self.question is None:
            self.question = QtQuestion(app, self)
            self._composer_slot.addWidget(self.question)
        if self.interactive_dialog is None:
            self.interactive_dialog = QtInteractiveDialog(app, self)
            self._composer_slot.addWidget(self.interactive_dialog)
        composer.labelled(self.composer_label)
        self.sync_status()

    def command_target_scope(self) -> QtThreadView:
        """The view holds its own thread identity and navigation, where Textual's asks the
        screen that presents it."""
        return self

    # ---- BoundViewHost contract ----

    MAX_LIVE_BLOCKS: ClassVar[int] = 1
    """Every refresh attempts commit; `CommitEvidence` retires only live blocks covered by saved history."""

    @property
    def transcript_history(self) -> HistoryPager:
        """`BoundViewHost.transcript_history`: the single transcript-page-producing
        child `BoundView` drives. `QtTranscriptHistory` satisfies the contract
        through the shared `CommittedHistoryBase` + `ReportsCoveredPages` bases."""
        return self.message_history

    # ---- BoundViewHost: Qt draws the blocks as rows of its one history model ----

    @property
    def live_blocks(self) -> tuple[object, ...]:
        return (self.transcript_history, *self.messages.live_blocks)

    def retire_blocks(self, blocks: Sequence[object]) -> Awaitable[None]:
        if not blocks:
            return settled()

        async def _retire() -> None:
            await self.output.retire_presentations(blocks)
            self.messages.retire_live(blocks)

        return _retire()

    def protected_blocks(self, candidates: Iterable[object]) -> set[object]:
        return set()

    def blocks_in_viewport(self, candidates: Sequence[object]) -> bool:
        return self.messages.live_in_viewport(candidates)

    def later_history(self, page, source, conversation_order: int):
        raise ValueError("Qt thread views draw live entries as history rows, so history never splits")

    def show_draft(self, draft, identity) -> None:
        self.messages.show_draft(DRAFT_FRAGMENTS.project_value(draft, identity, QT_FRAGMENT_CLASSES))
        self._ensure_activity_mounted()

    def clear_draft(self) -> None:
        self.messages.show_draft(())

    def empty_history(self) -> QtTranscriptHistory:
        return QtTranscriptHistory(self.messages, self, self.app)

    def attach_history(self, history) -> None:
        """The history becomes the view's one history: it observes its source and its state
        schedules the first page. Qt applies this at once, so there is nothing to wait for."""
        self.message_history = history
        history.observe_source()
        history.state.mounted(history)

    def mount_history(self, history, *, before=None):
        """`BoundViewHost.mount_history`: `BoundView` awaits the mount it asks for."""
        self.attach_history(history)
        return settled()

    def remove_history(self, history):
        history.close()
        return settled()

    def refresh_session_summary(self) -> None:
        self.thread_activity.sync()

    def resume_retained_history(self) -> None:
        self.message_history.state.resume_if_parked(self.message_history)

    def transcript_binding(self) -> BoundView:
        """Called by `ViewBinding.bound_to(view)` on `TranscriptPresentation.bind`: a
        thread publishes its transcript through this view, as Textual's
        `Conversation.transcript_binding`."""
        return BoundView(self)

    # ---- ThreadViewNavigation ----

    @property
    def navigation_mode(self) -> str:
        return self.mode

    @property
    def coordination_root(self) -> str | None:
        """The bus root this view's thread is read from, as `SessionScope` answers it."""
        return self.thread_identity.wire_root()
