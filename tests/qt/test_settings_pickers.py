"""The Settings page at a phone's size: its drop-downs list in the window and its sections
scroll as one page, in the real Qt client with the phone's touch gesture."""

from qt.conftest import populate
from support.qt_client import drive


def test_every_settings_drop_down_lists_inside_the_window(workspace):
    """Tap the panel picker, the scope selector, a section's choice field, and a choice field in
    the Settings window the app menu opens. Each lists its choices in its window's own menu: no
    widget is shown as its own top-level window (on Android that window's EGL surface aborts
    the app). The row tapped is applied: the page shown, the scope selected, the value chosen."""
    populate(workspace)
    drive(workspace, "settings_pickers")


def test_the_settings_page_scrolls_as_one_viewport(workspace):
    """Open every section. The page is the only scroll area in it and has nothing to scroll
    sideways; a finger's drag that starts on a section's header, and one that starts on a
    field, scrolls the page."""
    populate(workspace)
    drive(workspace, "settings_scroll")
