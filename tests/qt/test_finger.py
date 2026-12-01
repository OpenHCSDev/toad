"""Every scroll area scrolls under a finger, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_finger_drags_every_visible_scroll_area(workspace):
    """Drag every visible scroll area by finger on the welcome, sidebar, #comms, composer, picker
    popup, and menu dialogs. Every scrollable area actually scrolls. Taps and drags work through
    the window."""
    populate(workspace)
    drive(workspace, "finger")
