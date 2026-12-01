"""The tab strip scrolls at phone width, in the real Qt client."""

from qt.conftest import populate
from support.qt_client import drive

EXTRA_THREADS = ("claude-a", "opus-personal-model", "personal-model-curation",
                 "scratch-third", "claude-cloud-pm-run11")


def test_tab_strip_scrolls_and_no_titles_are_clipped(workspace):
    """Open six threads as tabs at phone width. The strip scrolls instead of squeezing. No tab
    title is cut short. The selected tab is in view. Right-click offers Move right and Close tab."""
    populate(workspace, extra_threads=EXTRA_THREADS)
    drive(workspace, "tab_strip")
