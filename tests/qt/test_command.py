"""Commands and forms, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_copy_command_and_rename_form(workspace):
    """Type / in #any. Run /copy: it copies the target. Run a refused /copy now: it flashes an
    error naming the current target. Open /rename-tag: a form opens with fields. Cancel it:
    no notice."""
    populate(workspace)
    drive(workspace, "command")
