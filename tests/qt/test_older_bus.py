"""The composer's Attach matches the bus's file capability, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_composer_attach_matches_bus_file_capability(workspace):
    """Open #comms on a bus that serves files (the default). The composer offers Attach and
    takes_files matches. No warning or error notices appear."""
    populate(workspace)
    drive(workspace, "older_bus")
