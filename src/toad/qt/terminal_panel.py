"""Qt embedded PTY terminal sidebar panel over the shared ``TerminalPanelView`` owner."""

from __future__ import annotations

from toad.qt.terminal_surface import QtTerminalPanel

from toad.qt.placement import DeferredSidebarPanel


class TerminalPanelDeferredSidebarPanel(DeferredSidebarPanel):
    @classmethod
    def create(cls, pane) -> QtTerminalPanel:
        return QtTerminalPanel(pane.app, pane)
