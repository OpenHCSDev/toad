"""Channel participants and double-tap, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive

EXTRA = ("claude-a", "opus-personal-model", "personal-model-curation",
         "scratch-third", "claude-cloud-pm-run11")


def test_channel_participants_and_double_tap(workspace):
    """Open #comms and a second channel at Pixel 8a width. Tap activity lines, open a thread,
    double-tap. No warning or error notices appear. Every notice is saved. A double-tap opens
    exactly one tab, not two."""
    populate(workspace, extra_threads=EXTRA)
    for name in EXTRA:
        workspace.comms.messaging.send(name, "#comms", f"message from {name}")
        workspace.comms.messaging.send("scratch-peer", name, f"direct to {name}")
    drive(workspace, "participants", seconds=180)
