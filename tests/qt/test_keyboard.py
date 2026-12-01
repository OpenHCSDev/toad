"""The phone's keyboard, in the real Qt client on a real bus."""

from support.qt_client import walk


def test_a_tap_on_the_composer_opens_the_keyboard_there(workspace):
    workspace.thread("sender", "team")
    workspace.thread("reader", "team")
    workspace.comms.messaging.send("sender", "reader", "To the reader")
    workspace.comms.messaging.send("sender", "#team", "To the channel")
    walk(workspace, "keyboard")
