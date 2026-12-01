"""The composer's Attach matches the bus's file capability, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_attach_shown_on_a_bus_that_serves_files(workspace):
    """A local scratch bus serves files (CoreAccess.serves returns True for every tool).
    The composer offers Attach and takes_files=True. No warning or error notices appear.

    The absent case (an older remote bus) needs a RemoteCoreAccess whose connector
    doesn't expose CommsMessageFilesTool. A scratch bus with a local connection always
    serves it, so FILES=absent can't pass here."""
    populate(workspace)
    drive(workspace, "older_bus", FILES="served")
