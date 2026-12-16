"""The agent-binding half of `ConversationSessionBinding`.

Both backends attach exactly one `AgentConnection` to a conversation view and react when
that attachment or its ready state changes. The three methods in the chain —
`bind_agent` / `apply_bound_agent` / `agent_connected` — live here as a toolkit-neutral
base: the concrete attachment write is shared (`bind_agent` → store + `attach_view`);
projecting and announcing the agent are backend hooks because they touch backend-specific
status widgets and app observers.

`AgentBoundConversation` is the plain base every conversation view inherits. The
companion `ObservedAgentBinding` mixin layers an `ObservedField[AgentConnection]`
descriptor on top for backends that don't have their own reactive attachment (Qt uses
it; Textual's `Conversation` keeps its `var[AgentConnection]` for now — follow-up PR
unifies the storage).
"""

from __future__ import annotations

from abc import abstractmethod

from toad.agent_binding import AgentConnection


class AgentBoundConversation:
    """A conversation view that binds to exactly one agent connection.

    Plain class (not an ABC) so both Qt's Shiboken metaclass and Textual's `_MessagePumpMeta`
    can inherit it directly without metaclass conflicts."""

    agent_binding: AgentConnection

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

    @abstractmethod
    def apply_bound_agent(self, agent: AgentConnection) -> None:
        """Project `agent`'s model/context/goal state onto the bound view."""

    @abstractmethod
    def agent_connected(self, agent: AgentConnection) -> None:
        """Flash a connection notice and record a usage milestone."""
