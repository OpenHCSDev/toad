"""Qt paints visible styled rows from the shared terminal; no transcript copy."""

from dataclasses import dataclass
from math import ceil

from live_surfaces.projection import SurfaceRepaint
from live_surfaces.terminal.ansi import TerminalDamage, TerminalState, WholeTerminal
from PySide6.QtCore import QPointF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QTextLayout
from PySide6.QtWidgets import QAbstractScrollArea
from toad.qt.surface_rows import QtSurfaceRows
from ui_theme.scheme import BackgroundColour


@dataclass(frozen=True)
class QtViewportRepaint(SurfaceRepaint):
    view: QtTerminalView

    def repaint_all(self) -> None:
        self.view.viewport().update()

    def repaint_rows(self, start: int, stop: int) -> None:
        view = self.view
        first = view.verticalScrollBar().value()
        top = max(start, first)
        bottom = min(stop, first + view.visible_rows)
        if top < bottom:
            view.viewport().update(QRect(
                0, (top - first) * view.row_height,
                view.viewport().width(), (bottom - top) * view.row_height,
            ))


class QtTerminalView(QtSurfaceRows, QAbstractScrollArea):
    """History size changes scrollbar geometry, never the number of rows painted."""

    resized = Signal(int, int)

    def __init__(self, renderer, parent=None) -> None:
        super().__init__(parent)
        self.renderer = renderer
        self.state: TerminalState | None = None
        self._layouts: dict[int, tuple[tuple, QTextLayout]] = {}
        font = QFont("monospace")
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.setFont(font)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        renderer.themed(self, self._theme_changed)

    @property
    def row_height(self) -> int:
        return max(1, self.fontMetrics().height())

    @property
    def cell_width(self) -> int:
        return max(1, self.fontMetrics().horizontalAdvance("M"))

    @property
    def visible_rows(self) -> int:
        return ceil(self.viewport().height() / self.row_height)

    def set_state(self, state: TerminalState) -> None:
        if state is not self.state:
            self.state = state
            self._layouts.clear()

    def _theme_changed(self) -> None:
        self._layouts.clear()
        self.viewport().update()

    def project_state(self, damage: TerminalDamage) -> None:
        state = self.state
        if state is None:
            return
        bar = self.verticalScrollBar()
        at_bottom = bar.value() == bar.maximum()
        bar.setPageStep(max(1, self.viewport().height() // self.row_height))
        bar.setRange(0, max(0, state.row_count - bar.pageStep()))
        horizontal = self.horizontalScrollBar()
        horizontal.setPageStep(max(1, self.viewport().width() // self.cell_width))
        horizontal.setRange(0, max(0, state.width - horizontal.pageStep()))
        if at_bottom:
            bar.setValue(bar.maximum())
        state.repaint(damage, QtViewportRepaint(self))

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        super().resizeEvent(event)
        self.resized.emit(
            max(1, self.viewport().width() // self.cell_width),
            max(1, self.viewport().height() // self.row_height),
        )
        if self.state is not None:
            self.project_state(WholeTerminal())

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802 - Qt virtual
        self.viewport().update()

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        painter = QPainter(self.viewport())
        painter.setClipRegion(event.region())
        painter.fillRect(event.rect(), QColor(self.renderer.theme(BackgroundColour)))
        state = self.state
        if state is None:
            return
        first = self.verticalScrollBar().value()
        left = -self.horizontalScrollBar().value() * self.cell_width
        self._layouts = self.paint_surface(
            painter, state, self.font(), QPointF(left, -first * self.row_height),
            self.viewport().rect(), self._layouts,
        )
