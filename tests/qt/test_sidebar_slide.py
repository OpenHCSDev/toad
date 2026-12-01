"""Sidebar slide, drag, and tab animations in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_drag_to_wall_folds_and_strip_click_reopens(workspace):
    """Drag the resize handle to the wall: the pane folds and keeps its extent. Click the strip:
    it reopens at the same extent. Drag the strip outward: it opens. Take the slider to zero: it
    folds. Opening a tab widens over frames; closing one shrinks a ghost over frames."""
    populate(workspace)
    drive(workspace, "slide")
