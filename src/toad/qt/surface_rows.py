"""Qt lays out borrowed styled rows independently of their terminal or HUD source."""

from collections.abc import Mapping
from functools import cached_property
from math import ceil, floor

from live_surfaces.surface import SurfaceRow, TextSurface
from PySide6.QtCore import QPointF, QRect, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPaintDevice, QPainter, QTextCharFormat, QTextLayout, QTextOption
from rich.console import Console
from rich.style import Style
from ui_theme.scheme import BackgroundColour, ForegroundColour

from toad.client.rich_text_body import palette_colour
from toad.qt.lines import QtLineRenderer


class QtSurfaceRows:
    """Native row layout shared by standalone terminals and embedded history surfaces."""

    renderer: QtLineRenderer

    @cached_property
    def surface_console(self) -> Console:
        return Console(force_terminal=True, color_system="truecolor")

    def surface_colours(self, style: Style) -> tuple[str, str]:
        fg = palette_colour(style, self.renderer.terminal.ansi) or self.renderer.theme(ForegroundColour)
        bg = palette_colour(Style(color=style.bgcolor), self.renderer.terminal.ansi) or self.renderer.theme(BackgroundColour)
        return (bg, fg) if style.reverse else (fg, bg)

    def surface_layout(self, row: SurfaceRow, font: QFont, device: QPaintDevice) -> QTextLayout:
        content = row.content
        if row.cursor_column is not None:
            content = content.copy()
            cursor = row.cursor_column
            if cursor >= len(content):
                content.append(" " * (cursor - len(content) + 1))
            content.stylize(Style(reverse=True), cursor, cursor + 1)
        layout = QTextLayout(content.plain, font, device)
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        layout.setTextOption(option)
        formats: list[QTextLayout.FormatRange] = []
        offset = 0
        for segment in content.render(self.surface_console, end=""):
            style = segment.style or Style.null()
            fg, bg = self.surface_colours(style)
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
            line.setLineWidth(max(1, content.cell_len * max(1, QFontMetrics(font, device).horizontalAdvance("M"))))
        layout.endLayout()
        return layout

    def paint_surface(
        self,
        painter: QPainter,
        surface: TextSurface,
        font: QFont,
        origin: QPointF,
        clip: QRect,
        layouts: Mapping[int, tuple[tuple[object, ...], QTextLayout]],
    ) -> dict[int, tuple[tuple[object, ...], QTextLayout]]:
        """Borrow and paint only intersecting rows; the caller owns placement and scrolling."""
        device = painter.device()
        metrics = QFontMetrics(font, device)
        row_height = max(1, metrics.height())
        font_key = (font.key(), device.logicalDpiX(), device.logicalDpiY(), device.devicePixelRatioF())
        first = max(0, floor((clip.top() - origin.y()) / row_height))
        stop = min(surface.row_count, ceil((clip.bottom() + 1 - origin.y()) / row_height))
        visible: dict[int, tuple[tuple[object, ...], QTextLayout]] = {}
        painter.save()
        painter.setClipRect(clip, Qt.ClipOperation.IntersectClip)
        try:
            for index in range(first, stop):
                top = round(origin.y() + index * row_height)
                row_rect = QRect(clip.left(), top, clip.width(), row_height)
                if not painter.clipRegion().intersects(row_rect):
                    if index in layouts:
                        visible[index] = layouts[index]
                    continue
                row = surface.row(index)
                key = (id(row.content), row.line_updates, row.fold_updates,
                       row.line_number, row.offset, row.cursor_column, row.padding_style,
                       font_key, self.renderer.scheme, self.renderer.terminal)
                cached = layouts.get(index)
                layout = cached[1] if cached is not None and cached[0] == key else self.surface_layout(row, font, device)
                visible[index] = key, layout
                _, bg = self.surface_colours(row.padding_style)
                painter.fillRect(row_rect, QColor(bg))
                layout.draw(painter, QPointF(origin.x(), top))
        finally:
            painter.restore()
        return visible
