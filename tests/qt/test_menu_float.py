"""Menus float and dismiss cleanly, in the real Qt client."""

import pytest

from qt.conftest import populate
from support.qt_client import drive


@pytest.mark.xfail(reason="walk step 6: send button 22px in a 62px box; check assumes button fills the box height")
def test_menus_float_outside_tap_closes_and_escape_closes(workspace):
    """Open the app menu, a message menu, and the sort menu. Each floats without moving content
    underneath. A tap outside closes it without acting. Escape closes it. The message menu opens
    at the pressed row; the sort menu under its button."""
    populate(workspace)
    drive(workspace, "menu_float")


def test_menu_text_descenders_are_not_clipped(workspace):
    """Open the menu at phone width. No line is drawn shorter than its font height: descenders
    on g, y, p, q are fully visible."""
    populate(workspace)
    drive(workspace, "menu_text")


def test_menu_entries_match_their_declarations(workspace):
    """Right-click on a channel line, thread line, tab, message, and Comms relationship. Each
    draws exactly its declared menu entries."""
    populate(workspace, extra_threads=("claude-a", "opus-personal-model"))
    workspace.comms.messaging.send("scratch-peer", "claude-a", "a direct message")
    drive(workspace, "menu_parity", seconds=180)
