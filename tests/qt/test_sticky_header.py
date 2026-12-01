"""The sticky header pins when a message spans the viewport, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive


def test_sticky_header_pins_mid_message_and_hides_on_own_row(workspace):
    """Scroll into the middle of a tall message: the header pins over the top row. Put the
    message's own header on the top row: the pinned copy hides."""
    populate(workspace)
    drive(workspace, "sticky")
