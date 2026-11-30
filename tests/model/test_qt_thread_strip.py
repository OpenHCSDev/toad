"""The bar beside a thread's composer is the sidebar's own tree, headed by the thread."""

from __future__ import annotations

from toad.qt.composer_strip import OperationalThreadStrip, PeerThreadStrip, ThreadHeadLine, ThreadStrip
from toad.qt.sidebar_tree import (
    ChannelActivitySidebar,
    ConversationRow,
    ConversationRows,
    GroupItem,
    RowFittedTree,
    SelectedChannelLine,
    WavingItem,
)
from toad.client.sidebar_lines import StripHeadLine
from toad.status_thread import ObservedActivity
from toad.client.prompt_stack import SessionStatusTitle


def test_both_bars_are_the_one_fitted_tree_and_both_heads_the_one_head():
    for bar in (ChannelActivitySidebar, ThreadStrip, OperationalThreadStrip, PeerThreadStrip):
        assert issubclass(bar, RowFittedTree) and issubclass(bar, ConversationRows)
        assert bar.fit_rows.__qualname__.split(".")[0] in {"RowFittedTree", "ChannelActivitySidebar"}
    for head in (SelectedChannelLine, ThreadHeadLine):
        assert issubclass(head, StripHeadLine) and issubclass(head, GroupItem) and issubclass(head, WavingItem)
        assert head.opens_expanded is StripHeadLine.opens_expanded
        assert head.activate is GroupItem.activate
    # A head is activated as a group, where the same channel's or thread's row elsewhere opens it.
    assert ConversationRow.activate is not GroupItem.activate
    assert "activate" not in vars(SelectedChannelLine) and "opens_expanded" not in vars(SelectedChannelLine)


def test_the_thread_bar_observes_as_every_activity_view_does():
    assert issubclass(ThreadStrip, ObservedActivity) and issubclass(ThreadStrip, SessionStatusTitle)
    assert ThreadStrip.coordination is ObservedActivity.coordination
    assert ThreadStrip.working is ObservedActivity.working
    assert ThreadStrip.inspect_label is SessionStatusTitle.inspect_label
