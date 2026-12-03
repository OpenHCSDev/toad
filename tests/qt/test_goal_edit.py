"""A thread's goal editor in the real Qt client on a real bus."""

from support.qt_client import walk


def goal_owner_with_peer(workspace) -> None:
    workspace.thread("goal-owner", "team")
    workspace.thread("peer", "team")
    workspace.comms.messaging.send("peer", "goal-owner", "Coordinate with me")


def test_goal_editor_offers_the_sidebars_threads_from_open_and_as_they_are_declared(workspace):
    """Typing @pe in the goal editor offers the peer, read when the editor opens; a thread
    declared while it is open is offered too (it follows each sidebar answer). Qt's goal editor
    was a bare text box with no @ completion at all."""
    goal_owner_with_peer(workspace)
    walk(workspace, "goal_mentions")


def test_refused_goal_edit_keeps_the_editor_open_with_the_draft(workspace):
    goal_owner_with_peer(workspace)
    walk(workspace, "goal_refusal")
