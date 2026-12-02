"""A thread sidebar draws only the panel its menu shows, in the real Qt client at phone size."""

from qt.conftest import populate
from support.qt_client import drive


def test_no_unadopted_panel_body_draws_over_the_thread_sidebar(workspace):
    """Each panel body is built parented to the pane before the menu adopts it as a page. Left
    shown, a body with no layout drew at the pane's top-left over the band: on the phone the
    Project file tree showed through the Coordination panel. Only the adopted page is drawn."""
    populate(workspace)
    drive(workspace, "unadopted_panels")
