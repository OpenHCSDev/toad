"""The Comms panel opens with the thread's coordination report, in the real Qt client at phone size."""

from qt.conftest import populate
from support.qt_client import drive


def test_comms_panel_head_names_the_bound_thread_its_bus_and_what_runs_it(workspace):
    """Open a thread on a 412x915 phone with its sidebar up. No sidebar panel draws the
    coordination report on its own; the Comms panel's head reads the bus root, the thread's
    name and Core's answer for what runs it."""
    populate(workspace, channels=4, directs=4, tall=False, scratch=0)
    drive(workspace, "comms_head")
