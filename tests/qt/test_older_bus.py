"""An older bus hides the attach button, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_older_bus_hides_attach_and_file_chips(workspace):
    """FILES=absent patches CoreAccess.serves to refuse CommsMessageFilesTool, the same
    answer a RemoteCoreAccess to an older Core gives. The real client path runs: the
    composer reads serves(), gets False, hides Attach, and draws no file chips."""
    populate(workspace)
    drive(workspace, "older_bus", FILES="absent")
