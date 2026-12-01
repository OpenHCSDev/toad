"""An older bus hides the attach button, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_older_bus_hides_attach_and_file_chips(workspace):
    """Open #comms with FILES=absent. The Attach button is hidden and there are zero file chips.
    No warning or error notices appear."""
    populate(workspace)
    drive(workspace, "older_bus", FILES="absent")
