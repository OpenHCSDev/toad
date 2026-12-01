"""Shared fixtures for Qt drive tests: a workspace with enough history to scroll."""

import os

TALL_MESSAGE = "\n".join(f"line {n} of a message taller than any window: " + "word " * 12 for n in range(1, 91))


def populate(workspace, *, channels: int = 60, directs: int = 40, tall: bool = True,
             scratch: int = 10, extra_threads: tuple[str, ...] = ()):
    """Put enough messages on the workspace's wire for the drive scenarios that need scrollable
    history, a tall message, and named threads."""
    workspace.thread("scratch-peer", "comms")
    workspace.thread("scratch-live-pipeline", "comms")
    for name in extra_threads:
        _register_external(workspace, name, ("comms", "scratch"))
    send = workspace.comms.messaging.send
    for index in range(channels):
        send("scratch-peer", "#comms", f"channel message {index}")
    if tall:
        send("scratch-peer", "#comms", TALL_MESSAGE)
    for index in range(directs):
        send("scratch-peer", "scratch-live-pipeline", f"direct message {index}")
    if scratch:
        _register_external(workspace, "scratch-channel-peer", ("scratch",))
        send("scratch-peer", "scratch-channel-peer", "a direct message")
        for index in range(scratch):
            send("scratch-channel-peer", "#scratch", f"scratch message {index}")


def _register_external(workspace, name: str, tags: tuple[str, ...]) -> None:
    """Register as an ExternalThread with a live PID, like the drive sweep does."""
    from agent_comms.execution.process_identity import ProcessIdentity
    from agent_comms.projects.checkouts import Checkout
    from agent_comms.registry.threads import ExternalThread

    workspace.comms.registry.declare(ExternalThread(
        name, frozenset(tags), Checkout(workspace.project),
        process_identity=ProcessIdentity.capture(os.getpid())))
