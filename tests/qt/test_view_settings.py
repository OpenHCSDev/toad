"""A view's Settings page, in the real Qt client on a real bus."""

from support.qt_client import walk


def test_one_settings_page_shows_sections_scope_sources_override_reset_and_global_writes(workspace):
    """The sidebar lists one Settings page; it draws OpenHCS's form over each group of the
    settings tree at the view's scope, with the TUI's source line under each label."""
    workspace.thread("member", "team")
    workspace.comms.messaging.send("member", "#team", "To the channel")
    walk(workspace, "view_settings")
