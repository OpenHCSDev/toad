"""Every window fits the phone, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_every_window_opens_inside_the_phone(workspace):
    """Open every OpensWindow action at phone width. No widget is drawn outside the app window.
    Every window is a PresentedWindow. On a phone, it fills the app; on a desktop, it floats.
    Settings pages fill at least 60% of the height with editable fields. At least four windows
    open."""
    populate(workspace)
    drive(workspace, "windows_phone")
