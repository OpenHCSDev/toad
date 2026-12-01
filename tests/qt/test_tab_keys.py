"""Tab keys, in the real Qt client on a real bus."""

from support.qt_client import walk


def test_the_tuis_tab_keys_select_revisit_and_move_tabs_in_qt(workspace):
    """Tristan: "some controls are not the same as in the TUI like the history and tab select
    and tab move are not using the TUI version as defaults"."""
    for name in ("sender", "reader", "other"):
        workspace.thread(name, "team")
    workspace.comms.messaging.send("sender", "reader", "To the reader")
    workspace.comms.messaging.send("sender", "other", "To the other")
    workspace.comms.messaging.send("sender", "#team", "To the channel")
    walk(workspace, "tab_keys")
