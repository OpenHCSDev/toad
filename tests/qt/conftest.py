"""Shared fixtures for Qt drive tests: a workspace with enough history to scroll."""

TALL_MESSAGE = "\n".join(f"line {n} of a message taller than any window: " + "word " * 12 for n in range(1, 91))


def populate(workspace, *, channels: int = 60, directs: int = 40, tall: bool = True,
             scratch: int = 10, extra_threads: tuple[str, ...] = ()):
    """Put enough messages on the workspace's wire for the drive scenarios that need scrollable
    history, a tall message, and named threads."""
    workspace.thread("scratch-peer", "comms")
    workspace.thread("scratch-live-pipeline", "comms")
    for name in extra_threads:
        workspace.thread(name, "comms", "scratch", running=True)
    send = workspace.comms.messaging.send
    for index in range(channels):
        send("scratch-peer", "#comms", f"channel message {index}")
    if tall:
        send("scratch-peer", "#comms", TALL_MESSAGE)
    for index in range(directs):
        send("scratch-peer", "scratch-live-pipeline", f"direct message {index}")
    if scratch:
        workspace.thread("scratch-channel-peer", "scratch")
        for index in range(scratch):
            send("scratch-channel-peer", "#scratch", f"scratch message {index}")
