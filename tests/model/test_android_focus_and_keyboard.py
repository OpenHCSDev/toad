"""Real widget tests for Android focus policy and keyboard layout."""

from __future__ import annotations
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from agent_comms.coordination.errors import CoordinationReadUnavailable
from agent_comms.transport.remote_core import ConnectorObserverClosed
from PySide6.QtCore import QRect
from PySide6.QtGui import QBrush, QColor, QTextDocument
from PySide6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem, QWidget
from toad.client.fragments import Shown, WireMessage
from toad.client.history_state import LatestReplacementViewportRequest
from toad.client.wire_pages import ObservedViewportRequest, RestyledViewportRequest
from toad.key_modes import Standard, VimInsert
from toad.markdown_links import LinkContext
from toad.preferences import DiffSettings
from toad.qt.history import QtHistoryWindow
from toad.qt.history_delegate import HistoryRowDelegate
from toad.qt.history_overlays import QtJumpBar
from toad.qt.lines import QtLineRenderer
from toad.qt.name_wave import QtSessionTabBar, QtTabWave
from toad.qt.overlay_scrollbar import OverlayScrollBar
from toad.qt.prompt_stack import QtInfoBar
from toad.qt.row_tiles import RowPictures
from toad.qt.theme import current_scheme
from toad.qt.virtual_scroll import VirtualRowCanvas
from toad.qt.sidebar_tree import ConversationRows, SidebarItem, TreeItemRows
from ui_theme.clock import AnimationClock
from toad.session_observation import GoalObservation, SessionObservation
from toad.sidebar_placement import BottomSidebarEdge, HeightSidebarEdge


def test_android_tab_switch_does_not_autofocus_composer_or_raise_ime(monkeypatch) -> None:
    """On AndroidPlatform (`auto_focus_composer = False`), ComposerPlaceholder and ComposerEditor
    use ClickFocus and only mount/raise the IME on an explicit tap (MouseFocusReason), never on
    implicit QStackedWidget focus transfers during tab switches."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    from types import SimpleNamespace
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFocusEvent
    from toad.client import platform as toad_platform
    from toad.client.platform import AndroidPlatform, LinuxPlatform
    from toad.qt.composer import ComposerEditor
    from toad.qt.conversation import ComposerPlaceholder

    assert LinuxPlatform.auto_focus_composer is True
    assert AndroidPlatform.auto_focus_composer is False
    monkeypatch.setattr(toad_platform, "host", AndroidPlatform)

    mounted: list[bool] = []
    view = SimpleNamespace(mount_composer=lambda *, focus=False: mounted.append(focus))
    placeholder = ComposerPlaceholder(view, 48)
    try:
        assert placeholder.focusPolicy() == Qt.FocusPolicy.ClickFocus
        # Implicit focus transfer (OtherFocusReason) must NOT mount with focus.
        placeholder.focusInEvent(QFocusEvent(QFocusEvent.Type.FocusIn, Qt.FocusReason.OtherFocusReason))
        assert mounted == []
        # Explicit tap (MouseFocusReason) DOES mount with focus.
        placeholder.focusInEvent(QFocusEvent(QFocusEvent.Type.FocusIn, Qt.FocusReason.MouseFocusReason))
        assert mounted == [True]
    finally:
        placeholder.close()

    ime_shown: list[bool] = []
    monkeypatch.setattr(ComposerEditor, "_show_ime_if_hidden", staticmethod(lambda: ime_shown.append(True)))
    from toad.key_modes import Standard
    fake_composer = SimpleNamespace(
        settings=SimpleNamespace(ui=SimpleNamespace(key_mode=Standard)),
        focus_changed=lambda _focused: None,
    )
    editor = ComposerEditor(fake_composer)
    try:
        assert editor.focusPolicy() == Qt.FocusPolicy.ClickFocus
        editor.focusInEvent(QFocusEvent(QFocusEvent.Type.FocusIn, Qt.FocusReason.OtherFocusReason))
        app.processEvents()
        assert ime_shown == []
        editor.focusInEvent(QFocusEvent(QFocusEvent.Type.FocusIn, Qt.FocusReason.MouseFocusReason))
        app.processEvents()
        assert ime_shown == [True]
    finally:
        editor.close()


def test_bottom_chrome_yields_to_keyboard_while_open_sidebars_stay() -> None:
    """Bottom-docked navigation and collapsed bottom sidebar toggle strips yield to the soft
    keyboard so the composer sits flush above the keyboard; open bottom sidebars (e.g.
    searching channels) and non-bottom edges stay visible."""
    from types import SimpleNamespace
    import inspect
    from PySide6.QtWidgets import QWidget
    from toad.markdown_links import ReferenceContext
    from toad.preferences import SavedSettings
    from toad.qt.side_bar import QtSideBar, QtWorkspaceChrome
    from toad.setting_choices import BottomNavigationBar, TopNavigationBar
    from toad.sidebar_arrangement import SidebarLayout
    from toad.sidebar_placement import (
        BottomSidebarEdge,
        ChannelsSidebarPlacement,
        LeftSidebarEdge,
        ThreadSidebarPlacement,
        TopSidebarEdge,
    )
    from toad.terminal_origin import LocalTerminal

    assert BottomNavigationBar.yields_to_keyboard is True
    assert TopNavigationBar.yields_to_keyboard is False
    assert BottomSidebarEdge.yields_to_keyboard is True
    assert TopSidebarEdge.yields_to_keyboard is False
    assert LeftSidebarEdge.yields_to_keyboard is False

    app = QApplication.instance() or QApplication([])
    clock = AnimationClock(lambda _interval: None)
    scheme = current_scheme(os.environ)
    concrete = [c for c in ReferenceContext.__subclasses__() if not inspect.isabstract(c)][0]
    renderer = QtLineRenderer(scheme, LinkContext(Path("."), concrete()), DiffSettings())
    parent = QWidget()
    parent.resize(360, 720)
    pages = QWidget(parent)
    layout = SidebarLayout(SavedSettings(), LocalTerminal)
    layout.move(ChannelsSidebarPlacement, BottomSidebarEdge)
    layout.move(ThreadSidebarPlacement, BottomSidebarEdge)
    layout.set_collapsed(ChannelsSidebarPlacement, True)
    layout.set_collapsed(ThreadSidebarPlacement, False)
    chrome = QtWorkspaceChrome(layout, pages, clock=clock, available=lambda _id: True, parent=parent)
    client = SimpleNamespace(
        settings=SimpleNamespace(sidebar=SimpleNamespace(toggle_hint=False)),
        renderer=renderer,
    )
    channels = QtSideBar(layout, ChannelsSidebarPlacement, QWidget(), heading=lambda: "all",
                         laid_out=lambda: None, client=client, parent=chrome)
    thread = QtSideBar(layout, ThreadSidebarPlacement, QWidget(), heading=lambda: "#comms",
                       laid_out=lambda: None, client=client, parent=chrome)
    chrome.sidebars = (channels, thread)

    assert chrome.presented_sidebars() == (channels, thread)
    chrome.set_keyboard_open(True)
    # Collapsed bottom strip hides; open bottom sidebar stays visible.
    assert chrome.presented_sidebars() == (thread,)
    chrome.set_keyboard_open(False)
    assert chrome.presented_sidebars() == (channels, thread)

    parent.deleteLater()
    app.processEvents()
