"""The agent-binding and thread-read owner shared by Textual and Qt conversation views.

Both backends attach one `AgentConnection` to a conversation view (`bind_agent` /
`apply_bound_agent` / `agent_connected`), read and settle its thread presentation
(`arm_thread_read` / `consume_thread_presentation`), and cancel its active bound turn
(`cancel_bound_turn`).
"""

from __future__ import annotations

from abc import abstractmethod

from toad.agent_binding import AgentConnection
from toad.client.prompt_composer import ComposerStatus
from toad.client.thread_binding_dispatch import ThreadBindingDispatch
from toad.client.thread_read import ThreadRead


class AgentBoundConversation(ComposerStatus, ThreadBindingDispatch):
    """A conversation view that binds to one agent connection and reads its thread presentation.

    Plain class (not an ABC) so both Qt's Shiboken metaclass and Textual's `_MessagePumpMeta`
    can inherit it directly without metaclass conflicts."""

    agent_binding: AgentConnection
    _thread_read: ThreadRead = ThreadRead()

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
