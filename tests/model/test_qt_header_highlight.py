"""A tapped message header is highlighted wherever it is drawn, for its whole time from the first paint."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from toad.qt.history import QtHistoryWindow, QtTopRow
from toad.qt.virtual_scroll import NO_TAP_HIGHLIGHT, HeaderTapHighlight


def part(message, index):
    return SimpleNamespace(source_identity=message, part_position=SimpleNamespace(index=index))


def test_it_is_the_messages_header_row_and_its_pinned_header():
    highlight = HeaderTapHighlight("m1")
    assert highlight.on_row(part("m1", 0))
    assert not highlight.on_row(part("m1", 3)) and not highlight.on_row(part("m2", 0))
    assert highlight.may_pin() and highlight.on_pinned(0, SimpleNamespace(message="m1"))
    assert not highlight.on_pinned(0, SimpleNamespace(message="m2"))
    assert not highlight.on_pinned(0, QtTopRow())


def window(**state):
    view = MagicMock(tap_highlight=HeaderTapHighlight("m1"), _tap_highlight_seen=False, **state)
    return view


def test_its_time_starts_when_it_is_first_painted():
    view = window()
    QtHistoryWindow._set_tap_highlight(view, HeaderTapHighlight("m2"))
    view._tap_highlight_timer.start.assert_not_called()
    QtHistoryWindow.tap_highlight_painted(view)
    QtHistoryWindow.tap_highlight_painted(view)
    view._tap_highlight_timer.start.assert_called_once_with()


def test_only_the_readers_own_scroll_ends_it():
    view = window(_scrolled_to=0, _restoring=True)
    QtHistoryWindow.scrolled(view, 400)
    view._clear_tap_highlight.assert_not_called()
    view._restoring = False
    QtHistoryWindow.scrolled(view, 800)
    view._clear_tap_highlight.assert_called_once_with()
    view.tap_highlight = NO_TAP_HIGHLIGHT
    QtHistoryWindow.scrolled(view, 900)
    view._clear_tap_highlight.assert_called_once_with()
