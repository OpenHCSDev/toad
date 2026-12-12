"""Qt embedded PTY terminal sidebar panel over the shared ``TerminalPanelView`` owner."""

from __future__ import annotations

from toad.qt.terminal_surface import QtTerminalPanel

from toad.qt.placement import DeferredSidebarPanel


class TerminalPanelDeferredSidebarPanel(DeferredSidebarPanel):
    @classmethod
    def build(cls, pane) -> QtTerminalPanel:
        panel = QtTerminalPanel(pane.app, pane)
        panel.setVisible(False)
        panel.bind(pane._view)
        return panel
