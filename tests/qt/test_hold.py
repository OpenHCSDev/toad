"""A held finger opens the menu, not a tap, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive

EXTRA = ("claude-a", "opus-personal-model", "personal-model-curation")


def test_held_finger_opens_menu_and_release_does_not_tap(workspace):
    """Hold a finger on a sidebar channel, a history row, and a tab at Pixel 8a size. The hold
    opens the same menu as a right-click. Releasing the finger does not also act as a tap."""
    populate(workspace, extra_threads=EXTRA)
    drive(workspace, "hold")
