"""A tall arrival stops at its head, not its bottom, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_tall_arrival_places_the_reader_at_the_head(workspace):
    """Open #scratch following its end. An external sender posts a message taller than the window.
    The reader stops following and is placed at the message's head, on the top row — not glided
    to the bottom (Tristan: a large message "comes in in one shot and it scrolls to the bottom")."""
    populate(workspace)
    workspace.thread("scratch-channel-peer", "scratch")
    for index in range(10):
        workspace.comms.messaging.send("scratch-channel-peer", "#scratch", f"scratch message {index}")
    drive(workspace, "tall_arrival", TARGET="#scratch", SENDER="scratch-peer")
