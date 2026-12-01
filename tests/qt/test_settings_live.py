"""Every setting with a declared Effect is visible in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_every_effect_setting_changes_the_view(workspace):
    """Open #comms. For each setting with a declared Effect, change it and read what the view
    draws. Every change is visible (before differs from after). Resetting restores the original."""
    populate(workspace)
    drive(workspace, "settings_live")
