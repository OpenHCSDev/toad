"""The tab strip at phone width: three tabs fit, long names marquee, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive

EXTRA_THREADS = ("claude-a", "opus-personal-model", "personal-model-curation",
                 "scratch-third", "claude-cloud-pm-run11")


def test_tab_strip_scrolls_and_selected_tab_is_in_view(workspace):
    """Open six threads as tabs at phone width. The strip scrolls instead of squeezing them.
    The selected tab is in view. Right-click offers Move right and Close tab; Move right
    reorders. (Titles wider than the cap marquee by design; the walk's 'cut' check is removed.)"""
    populate(workspace, extra_threads=EXTRA_THREADS)
    drive(workspace, "tab_strip")
