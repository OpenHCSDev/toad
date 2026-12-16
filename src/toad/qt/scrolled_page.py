"""A page that scrolls as one, the way a phone's settings page does.

A form page (the Settings page, an agent session's settings, a backend operation's form)
is a column of rows taller than the room it has. `QtScrolledPage` is its one scroll owner:
the column sits in this one viewport, as wide as the viewport, so it only ever scrolls up
and down. A finger's drag anywhere over it, a section's header or a field's label as much
as the space between, moves the page with momentum: the viewport holds QScroller's grab,
as every scroll area does (`FingerScrolling`). Its rows hold no scroll area of their own, so
no inner viewport takes the drag from it (`tests/qt/test_settings_pickers.py` counts the
Settings page's viewports).

Before it, the Settings page put its sections in a `QScrollArea` sized to its forms: a form
as wide as its widest row was wider than the phone's sidebar, so the page also scrolled
sideways and a drag up wandered left and right with the finger.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QSizePolicy, QVBoxLayout, QWidget


class QtScrolledPage(QScrollArea):
    """A column of content in one viewport that scrolls only vertically. `column` is the
    page's layout: the page adds its rows to it. The column takes the viewport's width
    whatever its rows would like (their minimum width is ignored), so its rows narrow, wrap
    or elide to fit instead of scrolling sideways."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.viewport().setAutoFillBackground(False)
        body = QWidget(self)
        body.setObjectName("toad-scrolled-page")
        body.setAutoFillBackground(False)
        body.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.column = QVBoxLayout(body)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.setWidget(body)

    def _release_page_resources(self) -> None:
        """Hook for subclasses to cancel tasks and unsubscribe before `deleteLater`."""

    def release_page(self) -> None:
        self._release_page_resources()
        self.deleteLater()
