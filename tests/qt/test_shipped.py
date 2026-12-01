"""The shipped app opens every view and runs every key without exceptions."""

import pytest

from qt.conftest import populate
from support.qt_client import drive

EXTRA = ("claude-a", "opus-personal-model", "personal-model-curation",
         "scratch-third", "claude-cloud-pm-run11")


@pytest.mark.wall_seconds(300)
def test_every_view_every_key_every_theme_no_exceptions(workspace):
    """Open every view kind. Press every bound key. Apply every theme. Open Attach. Close a
    waving thread. No exceptions, no notices, and each key press runs exactly one action
    matching the declared order."""
    populate(workspace, extra_threads=EXTRA)
    drive(workspace, "shipped", seconds=300, wal=False)
