"""Delivery preview toggle, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_delivery_preview_on_off_on(workspace):
    """Send messages with preview on, then off, then on again. With preview on the held count
    hides. With preview off there are no queue rows and the history height stays stable. After
    re-enabling, the held count is gone."""
    populate(workspace)
    drive(workspace, "delivery_preview")
