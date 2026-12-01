"""Per-frame work budget, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_no_owner_exceeds_the_frame_work_baseline(workspace):
    """Open #comms with sidebar waves running. Count Python functions entered per frame. No owner
    exceeds the baseline. No finger drag moves history sideways."""
    populate(workspace)
    drive(workspace, "frame_work")
