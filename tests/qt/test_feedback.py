"""A notice does not move the history, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_a_notice_does_not_move_the_viewport(workspace):
    """Open a thread slowly, then #comms, then force a notice. The viewport y stays the same:
    a notice appears without shifting the message the reader is looking at."""
    populate(workspace)
    drive(workspace, "feedback")
