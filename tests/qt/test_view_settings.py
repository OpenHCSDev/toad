"""A view's settings pages, in the real Qt client on a real bus."""

from support.qt_client import walk


def test_a_views_settings_name_their_source_override_reset_and_write_global_settings_globally(workspace):
    """The sidebar's settings pages draw OpenHCS's form over the view's settings, with the
    TUI's source line under each label."""
    workspace.thread("member", "team")
    workspace.comms.messaging.send("member", "#team", "To the channel")
    walk(workspace, "view_settings")
