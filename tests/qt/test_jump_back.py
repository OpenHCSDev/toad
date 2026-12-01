"""The back-to-bottom bar, in the real Qt client on a real bus."""

from qt.conftest import populate
from support.qt_client import drive


def test_jump_bar_appears_above_the_end_and_disappears_after_tap(workspace):
    """Scroll a screen above the end: the bar shows. Tap it: the view is at the end, following,
    and the bar is gone (it stayed until the next scroll, Tristan, Android, 2026-11-18)."""
    populate(workspace)
    drive(workspace, "jump_back")
