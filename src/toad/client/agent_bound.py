"""The agent-binding and thread-read owner shared by Textual and Qt conversation views.

Both backends attach one `AgentConnection` to a conversation view (`bind_agent` /
`apply_bound_agent` / `agent_connected`), read and settle its thread presentation
(`arm_thread_read` / `consume_thread_presentation`), and cancel its active bound turn
(`cancel_bound_turn`).
"""

from __future__ import annotations

from abc import abstractmethod

from toad.agent_binding import AgentConnection
from toad.client.thread_read import ThreadRead
from toad.turn_presentation import TurnPresentation
from agent_comms.registry.thread_presentation import NoThreadPresentation
from toad.transcript_publication import ObservedSourcePublication, TranscriptPresentation
from agent_comms.registry.thread_presentation import ThreadPresentation
from toad.core import events as core_events
from metaclass_registry.mro_dispatch import MroDispatch, handles
from collections.abc import Callable
from toad.conversation_turn import ConversationTurn
from toad.status_thread import StatusOwner
from toad.status_thread import StatusThread


class AgentBoundConversation(StatusOwner, TurnPresentation, MroDispatch):
    """A conversation view that binds to one agent connection and reads its thread presentation.

    Plain class (not an ABC) so both Qt's Shiboken metaclass and Textual's `_MessagePumpMeta`
    can inherit it directly without metaclass conflicts."""

    status_thread: Callable[[], StatusThread]
    turns: ConversationTurn
    _unpublished_presentation: ThreadPresentation
    transcript: TranscriptPresentation
    thread_status: object = ""
    composer_block: str = ""
    agent_binding: AgentConnection
    _thread_read: ThreadRead = ThreadRead()

    @property
    @abstractmethod
    def is_current_session(self) -> bool: ...

    def bind_agent(self, agent: AgentConnection) -> None:
        """Attach this view to an agent connection as its presenter."""
        self._store_agent_binding(agent)
        agent.attach_view(self)

    @property
    def bound_agent(self) -> AgentConnection:
        """The agent on this view: its live connection, or `NoAgentConnection` before one
        is bound."""
        return self.agent_binding

    def _store_agent_binding(self, agent: AgentConnection) -> None:
        """Persist the agent reference on the view; backends declare `agent_binding`."""
        self.agent_binding = agent

    def arm_thread_read(self) -> None:
        """Capture turn token and client authority for the next observed presentation."""
        self._thread_read = self.agent_binding.thread_read()

    def consume_thread_presentation(self) -> None:
        """Consume this thread's one observed presentation."""
        presentation = self.app.coordination_access.thread_status.open(
            self.status_thread().name
        ).presentation
        read = self._thread_read
        self.arm_thread_read()
        read.settle(presentation).present(self.thread_presented)

    def on_turn_cancelling(self) -> None:
        """Optional backend hook when a bound turn begins cancelling."""

    def report_turn_cancel_outcome(self, cancelled: bool) -> None:
        """Announce the cancel result through the backend's feedback surface."""
        if cancelled:
            self.flash_success("Turn cancelled")
        else:
            self.flash_error("Agent declined to cancel. Please wait.")

    async def cancel_bound_turn(self, agent) -> None:
        """Cancel the locally attached ACP agent's active turn (`AgentBase.cancel_turn`)."""
        self.feedback.flash("Cancelling agent turn…")
        self.turns.describe("Cancelling…")
        self.on_turn_cancelling()
        self.report_turn_cancel_outcome(await agent.cancel())

    @abstractmethod
    def apply_bound_agent(self, agent: AgentConnection) -> None:
        """Project `agent`'s model/context/goal state onto the bound view."""

    @abstractmethod
    def agent_connected(self, agent: AgentConnection) -> None:
        """Flash a connection notice and record a usage milestone."""

    def composed_status(self):
        return self.composer_block or self.thread_status

    def thread_observed(self, event: core_events.ThreadRowsChanged) -> None:
        self.consume_thread_presentation()

    @handles(ThreadPresentation)
    def _publish_thread_source(self, presentation: ThreadPresentation) -> None:
        if not self.transcript.readable:
            return
        if self.is_current_session:
            self._unpublished_presentation = NoThreadPresentation()
            self.transcript.source_requests.request(
                ObservedSourcePublication, presentation
            )
        else:
            self._unpublished_presentation = presentation

    @handles(core_events.SessionSelected)
    async def _thread_view_selected(self, event: core_events.SessionSelected) -> None:
        self.publish_selected_thread()

    def publish_selected_thread(self) -> None:
        """Publish the presentation held for the page that is actually selected.

        A selection event and a native page becoming visible are two ways the same fact
        reaches a frontend.  Restored Qt pages can become visible before their event
        subscription exists, so their ``shown`` boundary calls this same procedure.
        """
        if not self.is_current_session:
            return
        self.refresh_thread_status()
        self.dispatch_sync(self._unpublished_presentation)

    @handles(core_events.ObservedServiceChanged)
    async def _thread_route_observed(
        self, event: core_events.ObservedServiceChanged
    ) -> None:
        self.refresh_thread_status()
        # What a failed read left pending is published again now the bus is observed.
        self.transcript.retry()

    def history_loading(self) -> bool:
        """Whether this view's history is reading its first page: only a wire history pages
        in under a loading row, and its view answers for it."""
        return False

    def working(self) -> bool:
        return self.turns.owner.busy or self._observed_working or self.history_loading()

    @property
    def can_cancel_turn(self) -> bool:
        """Whether this view has an active turn that the composer's Stop button can cancel.
        Excludes `history_loading()` so loading saved history never turns Send into Stop."""
        return False

    def cancel_active_turn(self) -> None:
        """Cancel the active turn on this view, when one is running."""

    @property
    def _observed_working(self) -> bool:
        """Observed work cannot settle an independently owned ACP request."""
        return self.thread_activity.working

    @property
    def _observed_cancellable(self) -> bool:
        """True only when the observed thread is working and exposes a stoppable turn."""
        return self.thread_activity.can_stop

    """The thread status this view reads: a transcript view's scope opens it
    (`TranscriptView.status_thread`), a wire view's page source."""

    def refresh_thread_status(self) -> None:
        self.status_thread().refresh(self)
