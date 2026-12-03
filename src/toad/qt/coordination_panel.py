"""Qt rendering of the coordination status panel.

Draws the same `CoordinationStateReport` Textual's `CoordinationStatus` draws: the bound
thread's own answer from Core (`toad.client.coordination_panel`), with a Qt label and a
tooltip. One fact owner, two renderers.
"""
from __future__ import annotations

import asyncio
from collections.abc import Awaitable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.thread_sidebar_declarations import CoordinationSidebarPanel, ThreadSidebarPanelBody
from toad.client.coordination_panel import CoordinationStateReport, CoordinationStatusView
from toad.thread_identity import NoThreadIdentity
from toad.qt.metrics import UiGap


class QtCoordinationStatus(CoordinationStatusView, ThreadSidebarPanelBody, QWidget, metaclass=PyQtWidgetMeta):
    panel_type = CoordinationSidebarPanel

    """Compact 3-line summary of the wire, the bound thread and what runs it."""

    def __init__(self, app, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.app = app
        self._read: asyncio.Future[None] | None = None
        self.setWindowFlags(Qt.WindowType.Widget)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.frame, UiGap.normal, UiGap.frame, UiGap.frame)
        layout.setSpacing(0)
        self._label = QLabel("", self)
        self._label.setWordWrap(True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._label)
        self.identity_changed(NoThreadIdentity())

    @property
    def coordination_access(self):
        return self.app.coordination_access

    def start_read(self, read: Awaitable[None]) -> None:
        if self._read is not None:
            self._read.cancel()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            read.close()
            return
        self._read = asyncio.ensure_future(read)

    def show_report(self, report: CoordinationStateReport) -> None:
        self._label.setText(report.summary_text())
        self.setToolTip(report.tooltip_text())
