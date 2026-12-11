"""Qt paints visible styled rows from the shared terminal; no transcript copy."""

from dataclasses import dataclass
from math import ceil

from live_surfaces.projection import SurfaceRepaint
from live_surfaces.surface import SurfaceRow
from live_surfaces.terminal.ansi import TerminalDamage, TerminalState, WholeTerminal
from PySide6.QtCore import QPointF, QRect, Qt, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QTextCharFormat, QTextLayout, QTextOption
from PySide6.QtWidgets import QAbstractScrollArea
from rich.console import Console
from rich.style import Style
from toad.client.rich_text_body import palette_colour
from ui_theme.scheme import BackgroundColour, ForegroundColour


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


class QtTerminalView(QAbstractScrollArea):
    """History size changes scrollbar geometry, never the number of rows painted."""

    resized = Signal(int, int)

    def __init__(self, renderer, parent=None) -> None:
        super().__init__(parent)
        self.renderer = renderer
        self.state: TerminalState | None = None
        self._console = Console(force_terminal=True, color_system="truecolor")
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

    def _colours(self, style: Style) -> tuple[str, str]:
        fg = palette_colour(style, self.renderer.terminal.ansi) or self.renderer.theme(ForegroundColour)
        bg = palette_colour(Style(color=style.bgcolor), self.renderer.terminal.ansi) or self.renderer.theme(BackgroundColour)
        return (bg, fg) if style.reverse else (fg, bg)

    def _layout(self, row: SurfaceRow) -> QTextLayout:
        content = row.content.copy()
        if row.cursor_column is not None:
            cursor = row.cursor_column
            if cursor >= len(content):
                content.append(" " * (cursor - len(content) + 1))
            content.stylize(Style(reverse=True), cursor, cursor + 1)
        layout = QTextLayout(content.plain, self.font())
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        layout.setTextOption(option)
        formats: list[QTextLayout.FormatRange] = []
        offset = 0
        for segment in content.render(self._console, end=""):
            style = segment.style or Style.null()
            fg, bg = self._colours(style)
            char_format = QTextCharFormat()
            char_format.setForeground(QColor(fg))
            char_format.setBackground(QColor(bg))
            char_format.setFontWeight(QFont.Weight.Bold if style.bold else QFont.Weight.Normal)
            char_format.setFontItalic(bool(style.italic))
            char_format.setFontUnderline(bool(style.underline))
            char_format.setFontStrikeOut(bool(style.strike))
            span = QTextLayout.FormatRange()
            span.start = offset
            span.length = len(segment.text.encode("utf-16-le")) // 2
            span.format = char_format
            formats.append(span)
            offset += span.length
        layout.setFormats(formats)
        layout.beginLayout()
        line = layout.createLine()
        if line.isValid():
            line.setLineWidth(max(1, content.cell_len * self.cell_width))
        layout.endLayout()
        return layout

    def paintEvent(self, event) -> None:  # noqa: N802 - Qt virtual
        painter = QPainter(self.viewport())
        painter.setClipRegion(event.region())
        painter.fillRect(event.rect(), QColor(self.renderer.theme(BackgroundColour)))
        state = self.state
        if state is None:
            return
        first = self.verticalScrollBar().value()
        stop = min(state.row_count, first + self.visible_rows)
        left = -self.horizontalScrollBar().value() * self.cell_width
        retained: dict[int, tuple[tuple, QTextLayout]] = {}
        for index in range(first, stop):
            row = state.row(index)
            key = (id(row.content), row.line_updates, row.fold_updates, row.cursor_column, row.padding_style)
            cached = self._layouts.get(index)
            layout = cached[1] if cached is not None and cached[0] == key else self._layout(row)
            retained[index] = key, layout
            y = (index - first) * self.row_height
            rect = QRect(0, y, self.viewport().width(), self.row_height)
            if not event.region().intersects(rect):
                continue
            _, bg = self._colours(row.padding_style)
            painter.fillRect(rect, QColor(bg))
            layout.draw(painter, QPointF(left, y))
        self._layouts = retained
