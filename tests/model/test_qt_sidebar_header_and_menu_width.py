"""Regression tests for Qt sidebar channel-header alignment and QtMenu desktop width."""

from __future__ import annotations

import shiboken6
from PySide6.QtCore import QCoreApplication, QEvent, QSize, Qt
from PySide6.QtWidgets import QApplication, QStyledItemDelegate

from agent_comms.messaging.display_order import CreatedThreadSort
from toad.client.menu_entry import MenuEntry
from toad.client.sidebar_models import UnpaintedChannel
from toad.qt.menu import QtMenuRow, platform_input
from toad.qt.sidebar_tree import ChannelLine, ConversationRows, KeptLines, SidebarItem
from toad.setting_choices import ShownUnreadCount


def _qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


class _VariableHeightDelegate(QStyledItemDelegate):
    def sizeHint(self, option, index):  # type: ignore[override]
        height = index.data(Qt.ItemDataRole.SizeHintRole)
        if isinstance(height, QSize):
            return height
        return QSize(240, 50)


class _DummyRenderer:
    def themed(self, _widget, _callback) -> None:
        return

    def theme(self, _colour) -> str:
        return "#222222"


class _DummyWindow:
    renderer = _DummyRenderer()

    def channel_thread_sort(self, _scope: str):
        return CreatedThreadSort


def _make_tree() -> ConversationRows:
    tree = ConversationRows(_DummyWindow())
    tree._tone_brushes = {}
    return tree


def test_channel_header_stays_aligned_when_row_above_changes_height() -> None:
    """When a thread row above a channel header changes height via setData (dataChanged),
    `ConversationRows` must reposition `HeaderLineControl` to the channel row's new rect."""
    app = _qapp()
    tree = _make_tree()
    tree.setItemDelegateForColumn(0, _VariableHeightDelegate(tree))
    tree.resize(300, 400)

    with KeptLines(tree.invisibleRootItem()) as top:
        line_a = top.keep(ChannelLine.of("any", UnpaintedChannel("any"), counts=ShownUnreadCount))
        child_1 = SidebarItem()
        child_1.key = "child1"
        line_a.addChild(child_1)
        child_1.setData(0, Qt.ItemDataRole.SizeHintRole, QSize(240, 56))
        child_2 = SidebarItem()
        child_2.key = "child2"
        line_a.addChild(child_2)
        child_2.setData(0, Qt.ItemDataRole.SizeHintRole, QSize(240, 56))
        line_b = top.keep(ChannelLine.of("none", UnpaintedChannel("none"), counts=ShownUnreadCount))
    line_a.setExpanded(True)
    tree.show()
    app.processEvents()

    assert line_b.header is not None
    assert line_b.header.geometry() == tree.visualItemRect(line_b)

    child_1.setData(0, Qt.ItemDataRole.SizeHintRole, QSize(240, 50))
    child_2.setData(0, Qt.ItemDataRole.SizeHintRole, QSize(240, 50))
    app.processEvents()

    assert line_b.header.geometry() == tree.visualItemRect(line_b)
    tree.close()


def test_reordered_channel_line_remounts_live_header_widget() -> None:
    """Reordering `ChannelLine` items via `KeptLines` must replace the DeferredDelete'd
    `HeaderLineControl` with a live attached widget."""
    app = _qapp()
    tree = _make_tree()
    tree.resize(300, 300)

    with KeptLines(tree.invisibleRootItem()) as top:
        line_a = top.keep(ChannelLine.of("alpha", UnpaintedChannel("alpha"), counts=ShownUnreadCount))
        line_b = top.keep(ChannelLine.of("beta", UnpaintedChannel("beta"), counts=ShownUnreadCount))
    tree.show()
    app.processEvents()

    # Reverse order so KeptLines moves line_b ahead of line_a via takeChild/insertChild.
    with KeptLines(tree.invisibleRootItem()) as top:
        top.keep(ChannelLine.of("beta", UnpaintedChannel("beta"), counts=ShownUnreadCount))
        top.keep(ChannelLine.of("alpha", UnpaintedChannel("alpha"), counts=ShownUnreadCount))
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()

    assert tree.topLevelItem(0) is line_b
    assert tree.topLevelItem(1) is line_a
    assert line_b.header is not None and shiboken6.isValid(line_b.header)
    assert tree.itemWidget(line_b, 0) is line_b.header
    assert line_b.header.isVisible()
    assert line_b.header.geometry() == tree.visualItemRect(line_b)
    tree.close()


def test_qt_menu_row_size_hint_reflects_inner_layout_width() -> None:
    """`QtMenuRow.sizeHint()` must reflect its inner layout width instead of `QPushButton`'s
    empty button width, so desktop menus expand past the 220px floor."""
    _qapp()

    class _Display:
        input_modality = platform_input()

        def row_keys(self, _entry: MenuEntry) -> str:
            return "n"

        def row_text(self, entry: MenuEntry) -> str:
            return f"{entry.label} — {entry.description}" if entry.description else entry.label

        def row_subtext(self, _entry: MenuEntry) -> str:
            return ""

    entry = MenuEntry(
        label="New session",
        run=lambda: None,
        description="Start this launch's session with the configured agent",
    )
    row = QtMenuRow(entry, _Display(), lambda _: None)
    assert row.sizeHint().width() >= row._inner.sizeHint().width()
    assert row.sizeHint().width() > 300
