"""Verify open tab, goal source, composer label, and status strip follow renamed threads."""

from __future__ import annotations

from types import SimpleNamespace

from agent_comms.registry.thread_identity import RecordedThreadIncarnation
from toad.client.goal_source import CommsGoalSource


def test_comms_goal_source_resolves_renamed_thread_incarnation() -> None:
    original = RecordedThreadIncarnation("sol-pi-session-input-antigravity", 1797300000.0)
    observation = SimpleNamespace(
        known_thread_name=lambda root, inc: "agy-pm1" if inc == original else inc.name,
    )
    app = SimpleNamespace(
        coordination_access=SimpleNamespace(observation=observation),
    )
    source = CommsGoalSource(app, original, "/tmp/bus")
    current = source._current_owner()
    assert current.name == "agy-pm1"
    assert current == original
