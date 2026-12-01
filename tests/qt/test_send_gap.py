"""No visual gap between preview and history when sending rapidly."""

from qt.conftest import populate
from support.qt_client import drive


def test_no_message_disappears_between_preview_and_history(workspace):
    """Send 10 messages rapidly and sample every 16 ms. No message is ever in neither preview nor
    history: the transition is seamless. No drawn messages linger in preview after delivery."""
    populate(workspace)
    drive(workspace, "send_gap")
