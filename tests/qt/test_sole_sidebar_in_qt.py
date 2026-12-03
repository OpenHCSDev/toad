"""The sidebar fills the window when it holds no tabs, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_sole_sidebar_fills_the_window_and_returns_on_close(workspace):
    """With no tab the sidebar gets the whole window: banner, bus, search, channels, buses all
    visible. Opening #comms gives one tab and the sidebar returns to its placement. Closing
    that tab gives the window back to the sidebar."""
    populate(workspace)
    drive(workspace, "sole_sidebar")
