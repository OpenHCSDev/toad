"""Escape returns to the tail and then dismisses the draft, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_escape_scrolls_to_tail_then_dismisses_draft(workspace):
    """Scroll off the tail in #comms and scratch-live-pipeline. Press Escape in the composer:
    the view jumps to its latest row (BackToBottomAction). At the tail, Escape dismisses the
    unsent draft."""
    populate(workspace)
    drive(workspace, "escape")
