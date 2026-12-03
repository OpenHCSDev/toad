"""Holding the sidebar's bar reveals its size slider, in the real Qt client at phone size."""

from qt.conftest import populate
from support.qt_client import drive


def test_a_held_press_on_the_sidebar_bar_reveals_the_slider_and_a_short_or_moved_one_does_not(workspace):
    """On a 412x915 phone with the thread sidebar open: a 0.4 s press on its bar, and a press
    that moves before it lets go, leave the size slider hidden; a 1.4 s hold reveals it and
    leaves the sidebar open."""
    populate(workspace, channels=4, directs=4, tall=False, scratch=0)
    drive(workspace, "sidebar_hold")
