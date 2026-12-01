"""Sending a message in a thread, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_thread_send_draws_the_message(workspace):
    """Open a thread and send one message. The view takes input before the send. The composer
    shows no failure or refusal. The message is drawn."""
    populate(workspace, extra_threads=("CLM-ref2",))
    drive(workspace, "thread_send", TARGET="CLM-ref2")
