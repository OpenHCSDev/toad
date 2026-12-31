"""Toad's banner as Qt draws it: the welcome's title and the first frame's.

It imports only Qt and the banner's text, so Qt's first frame (`toad.qt.splash`) can draw it
before the client loads."""

from __future__ import annotations

from PySide6.QtCore import QPointF
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter
from PySide6.QtWidgets import QSizePolicy, QWidget

from pyqt_reactive.android.glyph_fonts import MONOSPACE_FAMILY
from toad.welcome_banner import WelcomeBanner


class Banner(WelcomeBanner, QWidget):
    """Toad's banner, filling the width it is given in whole characters, as the terminal
    draws it: each character in its own cell of the grid. Its font is the bundled Noto Sans
    Mono (`pyqt_reactive.android.glyph_fonts`), which holds the blocks and box drawing; Android's own
    monospace font has neither. It takes the width and never asks for one."""

    LINES = WelcomeBanner.TEXT.splitlines()  # the shared banner, as Textual's SidebarBanner draws it
    COLUMNS = max(map(len, LINES))

    def __init__(self, colour: str) -> None:
        super().__init__()
        self.colour = QColor(colour)
        font = QFont(MONOSPACE_FAMILY)
        font.setStyleHint(QFont.StyleHint.TypeWriter)
        self.setFont(font)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)

    def paint_in(self, colour: str) -> None:
        self.colour = QColor(colour)
        self.update()

    def cell(self) -> float:
        return self.contentsRect().width() / self.COLUMNS

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        font = self.font()
        advance = QFontMetricsF(font).horizontalAdvance("\u2588") / font.pointSizeF()
        font.setPointSizeF(max(4.0, self.cell() / advance))
        self.setFont(font)
        self.setFixedHeight(round(len(self.LINES) * QFontMetricsF(font).height()))

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self.colour)
        metrics = QFontMetricsF(self.font())
        cell, left, top = self.cell(), self.contentsRect().left(), self.contentsRect().top()
        for row, line in enumerate(self.LINES):
            baseline = top + row * metrics.height() + metrics.ascent()
            for column, character in enumerate(line):
                if not character.isspace():
                    painter.drawText(QPointF(left + column * cell, baseline), character)
