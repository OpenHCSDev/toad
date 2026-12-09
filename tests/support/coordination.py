"""Coordination facts as Core's ACP extension carries them, for tests that hand them to an agent."""

from __future__ import annotations

from pathlib import Path

from agent_comms.execution.acp_extension import CoordinationChangedUpdate
from agent_comms.execution.session_updates import encode_updates
from agent_comms.execution.child_process import ProcessIdentity
from agent_comms.execution.context_reading import ContextReading, UnmeasuredContext
from agent_comms.projects.checkouts import Checkout


def coordination_fact(comms, thread, *, owner=ProcessIdentity(1, 1), model="fixture-model", thinking_level=None,
                      worktree=None, title=None,
                      context_usage: ContextReading = UnmeasuredContext()) -> CoordinationChangedUpdate:
    """The fact Core carries for a thread declared on `comms`, with the registry's own incarnation:
    an invented one names a thread Core never declared, and every source check refuses it."""
    # Core declares model a str and context usage a ContextReading (7c5fdc279, 3e7aabe09).
    declared = comms.registry.require(thread)
    return CoordinationChangedUpdate(
        declared.incarnation, str(comms.root), owner,
        Checkout(Path(worktree or comms.root)), model, thinking_level, title or thread, context_usage,
        declared.model, comms.threads.connection(thread))


def carrying(*facts) -> dict:
    """An otherwise empty agent message chunk whose metadata carries Core updates."""
    return {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": ""},
            "_meta": encode_updates(*facts)}
