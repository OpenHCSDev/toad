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

    @cached_property
    def _surface_text_option(self) -> QTextOption:
        option = QTextOption()
        option.setWrapMode(QTextOption.WrapMode.NoWrap)
        return option

    @cached_property
    def _surface_palette_guard(self) -> list[tuple[object, ...]]:
        return [()]

    @cached_property
    def _surface_style_entries(self) -> dict[Style, tuple[str, str, QColor, QColor, QTextCharFormat]]:
        return {}

    def _surface_style_entry(self, style: Style) -> tuple[str, str, QColor, QColor, QTextCharFormat]:
        palette_key = (self.renderer.scheme, self.renderer.terminal)
        entries = self._surface_style_entries
        if self._surface_palette_guard[0] != palette_key:
            self._surface_palette_guard[0] = palette_key
            entries.clear()
        try:
            return entries[style]
        except KeyError:
            if len(entries) >= 512:
                entries.clear()
            fg = palette_colour(style, self.renderer.terminal.ansi) or self.renderer.theme(ForegroundColour)
            bg = palette_colour(Style(color=style.bgcolor), self.renderer.terminal.ansi) or self.renderer.theme(BackgroundColour)
            if style.reverse:
                fg, bg = bg, fg
            fg_colour = QColor(fg)
            bg_colour = QColor(bg)
            char_format = QTextCharFormat()
            char_format.setForeground(fg_colour)
            char_format.setBackground(bg_colour)
            char_format.setFontWeight(QFont.Weight.Bold if style.bold else QFont.Weight.Normal)
            char_format.setFontItalic(bool(style.italic))
            char_format.setFontUnderline(bool(style.underline))
            char_format.setFontStrikeOut(bool(style.strike))
            entry = (fg, bg, fg_colour, bg_colour, char_format)
            entries[style] = entry
            return entry

    def surface_colours(self, style: Style) -> tuple[str, str]:
        fg, bg, _, _, _ = self._surface_style_entry(style)
        return fg, bg

    def surface_layout(
        self,
        row: SurfaceRow,
        font: QFont,
        device: QPaintDevice,
        *,
        cell_width: int = 0,
    ) -> QTextLayout:
        content = row.content
        if row.cursor_column is not None:
            content = content.copy()
            cursor = row.cursor_column
            if cursor >= len(content):
                content.append(" " * (cursor - len(content) + 1))
            content.stylize(Style(reverse=True), cursor, cursor + 1)
        layout = QTextLayout(content.plain, font, device)
        layout.setTextOption(self._surface_text_option)
        formats: list[QTextLayout.FormatRange] = []
        offset = 0
        for segment in content.render(self.surface_console, end=""):
            style = segment.style or Style.null()
            text = segment.text
            span = QTextLayout.FormatRange()
            span.start = offset
            span.length = len(text) if text.isascii() else len(text.encode("utf-16-le")) // 2
            span.format = self._surface_style_entry(style)[4]
            formats.append(span)
            offset += span.length
        layout.setFormats(formats)
        layout.beginLayout()
        line = layout.createLine()
        if line.isValid():
            advance = cell_width or max(1, QFontMetrics(font, device).horizontalAdvance("M"))
            line.setLineWidth(max(1, content.cell_len * advance))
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
        cell_width = max(1, metrics.horizontalAdvance("M"))
        font_key = (font.key(), device.logicalDpiX(), device.logicalDpiY(), device.devicePixelRatioF())
        first = max(0, floor((clip.top() - origin.y()) / row_height))
        stop = min(surface.row_count, ceil((clip.bottom() + 1 - origin.y()) / row_height))
        visible: dict[int, tuple[tuple[object, ...], QTextLayout]] = {}
        painter.save()
        painter.setClipRect(clip, Qt.ClipOperation.IntersectClip)
        clip_region = painter.clipRegion()
        try:
            for index in range(first, stop):
                top = round(origin.y() + index * row_height)
                row_rect = QRect(clip.left(), top, clip.width(), row_height)
                if not clip_region.intersects(row_rect):
                    if index in layouts:
                        visible[index] = layouts[index]
                    continue
                row = surface.row(index)
                key = (id(row.content), row.line_updates, row.fold_updates,
                       row.line_number, row.offset, row.cursor_column, row.padding_style,
                       font_key, self.renderer.scheme, self.renderer.terminal)
                cached = layouts.get(index)
                layout = (
                    cached[1]
                    if cached is not None and cached[0] == key
                    else self.surface_layout(row, font, device, cell_width=cell_width)
                )
                visible[index] = key, layout
                painter.fillRect(row_rect, self._surface_style_entry(row.padding_style)[3])
                layout.draw(painter, QPointF(origin.x(), top))
        finally:
            painter.restore()
        return visible
