from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from math import ceil

from pyqt_reactive.widgets.shared.list_item_delegate import (
    MultilinePreviewItemDelegate,
    PreviewWrapMode,
)
from pyqt_reactive.widgets.shared.list_item_text_rendering import PreparedTextLayout
from PySide6.QtCore import QModelIndex, QPointF, QRect, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QCursor,
    QFont,
    QFontMetricsF,
    QImage,
    QPainter,
    QTextCharFormat,
    QTextLayout,
)
from PySide6.QtWidgets import QStyle, QStyleOptionViewItem, QTreeWidget

from toad.client import platform as toad_platform
from toad.client.name_wave import BandCells


class QtWaveBandCache(BandCells):
    """Shared baked accent-band `QTextLayout` cache for Qt widgets waving a band across a bold
    title.

    Baking the band's `FormatRange` into `QTextLayout.setFormats` per `(base_layout, start, end)`
    lets `QTextLayout.draw(painter, origin)` take Qt's fast no-selections path (~2.4x faster than
    passing dynamic `selections` on every 60-120 Hz wave tick) while bounding cache entries."""

    KEPT = 256
    """How many base bold titles are kept; past it they are cleared."""
    BANDED_KEPT = 2048
    """How many baked `(base_layout, spans)` band layouts are kept via LRU eviction."""
    ROW_IMAGES_KEPT = 1024
    """How many rendered static sidebar row images are kept via LRU bucket eviction."""
    CHROME_IMAGES_KEPT = 64
    """How many shared static row-chrome backgrounds are kept for waving rows."""

    def _init_wave_ink(self, accent: QColor) -> None:
        self.accent = accent
        self.accent_format = QTextCharFormat()
        self.accent_format.setForeground(accent)
        # Baked bold+accent QTextLayouts keyed by `(id(base), spans)`.
        self._banded: OrderedDict[tuple[int, tuple[tuple[int, int], ...]], tuple[QTextLayout, QTextLayout]] = OrderedDict()
        self._inks: OrderedDict[tuple[tuple[tuple[int, int], ...], int], tuple[tuple[QTextLayout.FormatRange, ...], ...]] = OrderedDict()

    def _set_wave_accent(self, accent: QColor) -> None:
        self.accent = accent
        self.accent_format.setForeground(accent)
        self._banded.clear()
        self._inks.clear()

    @staticmethod
    def clone_layout(
        base: QTextLayout,
        *,
        font: QFont | None = None,
        text: str | None = None,
        extra_formats: tuple[QTextLayout.FormatRange, ...] = (),
    ) -> QTextLayout:
        """Clone `base` onto the same line breaks with an optional bold font, text swap, or extra format."""
        source_text = base.text() if text is None else text
        cloned = QTextLayout(source_text, base.font() if font is None else font)
        cloned.setCacheEnabled(True)
        cloned.setTextOption(base.textOption())
        formats = list(base.formats())
        if text is not None and formats:
            old_len, new_len = len(base.text()), len(source_text)
            if old_len != new_len:
                adjusted = []
                for fmt in formats:
                    if fmt.start == 0 and fmt.length == old_len:
                        updated = QTextLayout.FormatRange()
                        updated.start, updated.length, updated.format = 0, new_len, fmt.format
                        adjusted.append(updated)
                    else:
                        adjusted.append(fmt)
                formats = adjusted
        formats.extend(extra_formats)
        cloned.setFormats(formats)
        cloned.beginLayout()
        for number in range(base.lineCount()):
            line, laid = cloned.createLine(), base.lineAt(number)
            if not line.isValid():
                break
            line.setLineWidth(laid.width())
            line.setPosition(laid.position())
        cloned.endLayout()
        return cloned

    def band_inks(
        self, spans: tuple[tuple[int, int], ...], length: int
    ) -> tuple[tuple[QTextLayout.FormatRange, ...], ...]:
        """The accent ranges `spans` cover on a title of `length` characters, clipped to it, as
        the one ink list a layout draws (none when nothing is on the title). Built once per
        `(spans, length)`: a wave tick only moves which cached list is drawn."""
        key = (spans, length)
        if key not in self._inks:
            ranges = []
            for start, end in spans:
                start, end = min(length, max(0, start)), min(length, max(0, end))
                if start < end:
                    band = QTextLayout.FormatRange()
                    band.start, band.length, band.format = start, end - start, self.accent_format
                    ranges.append(band)
            while len(self._inks) >= self.BANDED_KEPT:
                self._inks.popitem(last=False)
            self._inks[key] = (tuple(ranges),) if ranges else ()
        else:
            self._inks.move_to_end(key)
        return self._inks[key]

    def baked_band_layout(self, base: QTextLayout, spans: tuple[tuple[int, int], ...]) -> QTextLayout:
        """`base` with the band's `spans` baked into its `FormatRange`s, cached per `(base, spans)`."""
        key = (id(base), spans)
        hit = self._banded.get(key)
        if hit is not None and hit[0] is base:
            self._banded.move_to_end(key)
            return hit[1]
        inks = self.band_inks(spans, len(base.text()))
        baked = self.clone_layout(base, extra_formats=inks[0]) if inks else base
        while len(self._banded) >= self.BANDED_KEPT:
            self._banded.popitem(last=False)
        self._banded[key] = (base, baked)
        return baked


@dataclass(frozen=True)
class RowWave:
    """The wave of the row a cold `super().paint()` is shaping: whether it runs, and the band's
    cells for its inks."""

    running: bool
    spans: tuple[tuple[int, int], ...] = ()
    spinner: tuple[str, str] = ("", "")

    def row_running(self, view: QTreeWidget, index: QModelIndex) -> bool:
        return self.running


class OutsideColdPaint(RowWave):
    """No cold paint is shaping a row: Qt asked for prepared text on its own, so the row's
    item says whether it waves."""

    def row_running(self, view: QTreeWidget, index: QModelIndex) -> bool:
        item = view.itemFromIndex(index)
        return item is not None and item.wave_active


OUTSIDE_COLD_PAINT = OutsideColdPaint(False)


class QtNameWaveDelegate(QtWaveBandCache, MultilinePreviewItemDelegate):
    """The sidebar's row delegate: a line whose thread works (`SidebarItem.wave_span`) draws
    its title bold with the band's cells in the accent, as Textual's `ViewLabel` paints its
    first row. Title and detail rows share the UI font's line spacing even when symbols
    select a fallback font.

    A frame of the wave changes which characters are in the accent and nothing else: the bold
    title (`bold_titled`) and each accent band position (`baked_band_layout`) are laid out once
    and drawn through Qt's fast selection-free `QTextLayout.draw(painter, origin)` path."""

    def __init__(self, accent: QColor, *args) -> None:
        super().__init__(*args)
        self._init_wave_ink(accent)
        # A row's prepared text and the same text with its title bold, by the prepared text's
        # identity: pyqt-reactive hands the same prepared text back until the row's text,
        # font or width changes, and a changed one is another object.
        self.bold: dict[int, tuple[PreparedTextLayout, PreparedTextLayout, int]] = {}
        self._spinner_layouts: dict[tuple[int, str], tuple[PreparedTextLayout, PreparedTextLayout]] = {}
        self._text_origin = QPointF(self.TEXT_INSET_X, self.TEXT_INSET_Y)
        self._view = self.parent()
        self._viewport = self._view.viewport()
        self._row_images: OrderedDict[
            int,
            tuple[
                object,
                dict[tuple, tuple[QImage, bool]],
            ],
        ] = OrderedDict()
        self._row_image_count = 0
        self._chrome_images: OrderedDict[tuple, QImage] = OrderedDict()
        self._active_wave: RowWave = OUTSIDE_COLD_PAINT
        self._hover_highlights = toad_platform.host.input_modality.hover_highlights

    def _set_wave_accent(self, accent: QColor) -> None:
        super()._set_wave_accent(accent)
        self.bold.clear()
        self._spinner_layouts.clear()
        self._row_images.clear()
        self._row_image_count = 0
        self._chrome_images.clear()

    def forget_rows(self, *_changed) -> None:
        self._spinner_layouts.clear()
        self._row_images.clear()
        self._row_image_count = 0
        self._chrome_images.clear()
        super().forget_rows(*_changed)

    def _rows_forgotten(self, rows) -> None:
        for row in rows:
            rid = id(row)
            bucket = self._row_images.get(rid)
            if bucket is not None and bucket[0] is row:
                self._row_image_count -= len(bucket[1])
                self._row_images.pop(rid, None)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        row = self._rows.get((index.row(), index.column(), index.internalId()))
        if row is None:
            row = self.prepared_row(index)
        if row.object_state_path and self._manager is not None:
            super().paint(painter, option, index)
            return
        view = self._view
        rect = option.rect
        item = view.itemFromIndex(index)
        # What the clock's frame stored, read here once a row a frame: asking the line
        # by methods cost 16 Python calls a frame in the gate's count. Never read
        # `option.state` here — PySide6 constructs a Python `QStyle.StateFlag` enum per call.
        running = item is not None and item.wave_active
        span = item.painted_span if running else ()
        spinner = item._spinner_glyph if running else ("", "")
        dpr = view._paint_dpr or painter.device().devicePixelRatioF()
        vp_width = view._paint_vp_width or self._viewport.width()
        selected = view._paint_can_select and item is not None and item.isSelected()
        has_focus = view._paint_can_focus and view.hasFocus()
        is_active = view._paint_active
        hovered = (
            self._hover_highlights
            and view.underMouse()
            and rect.contains(self._viewport.mapFromGlobal(QCursor.pos()))
        )
        rid = id(row)
        wraps = (
            view.wordWrap()
            if row.wrap_mode is None
            else row.wrap_mode is PreviewWrapMode.WRAPPED
        )
        bg_rgba = item._painted_rgba if item is not None else 0
        disclosure = item._disclosure_state if item is not None else 0
        disc_hover = disclosure > 0 and view._disclosure_active_item is item
        sort_pill = item._sort_pill_text if item is not None else ""
        sort_pill_width = item._sort_pill_width if sort_pill and item is not None else 0
        sort_hover = bool(sort_pill) and view._sort_active_item is item
        frame = QRect(rect)
        if wraps:
            frame.setLeft(0)
            frame.setWidth(vp_width)
        width, height = frame.width(), frame.height()
        if width <= 0 or height <= 0:
            return
        gutter = view._cached_disclosure_gutter if disclosure > 0 else 0
        text_width = max(1, vp_width - self.TEXT_INSET_X * 2) if wraps else None
        prepared = (
            row.texts.get((selected, text_width))
            if (running and row.scheme is None and row.leading_marker is None and not row.disclosure)
            else None
        )
        kept_bold = self.bold.get(id(prepared)) if prepared is not None else None
        if kept_bold is not None and kept_bold[0] is prepared:
            # Fast path for waving rows: blit one shared static chrome image (background +
            # QSS item chrome + disclosure + sort pill) and draw the pre-baked bold text
            # directly onto `painter`. Zero per-frame QImage allocations, zero CE_ItemViewItem
            # calls, and zero eviction of idle rows from `_row_images`.
            chrome_key = (
                width, height, selected, has_focus, is_active, hovered, dpr,
                bg_rgba, disclosure, disc_hover, sort_pill, sort_pill_width, sort_hover, gutter,
            )
            chrome = self._chrome_images.get(chrome_key)
            if chrome is not None:
                self._chrome_images.move_to_end(chrome_key)
            else:
                chrome = self._build_row_chrome(
                    option, index, view, item, width, height, dpr,
                    bg_rgba, gutter, disclosure, disc_hover, sort_pill, sort_hover,
                )
                while len(self._chrome_images) >= self.CHROME_IMAGES_KEPT:
                    self._chrome_images.popitem(last=False)
                self._chrome_images[chrome_key] = chrome
            if dpr != 1.0:
                painter.save()
                painter.scale(1.0 / dpr, 1.0 / dpr)
                painter.drawImage(round(frame.left() * dpr), round(frame.top() * dpr), chrome)
                painter.restore()
            else:
                painter.drawImage(frame.left(), frame.top(), chrome)
            bold_layout = kept_bold[1]
            if spinner[0] and spinner[0] != spinner[1]:
                sp_hit = self._spinner_layouts.get((id(bold_layout), spinner[1]))
                if sp_hit is not None and sp_hit[0] is bold_layout:
                    titled = sp_hit[1]
                else:
                    titled = self._with_spinner(bold_layout, spinner)
            else:
                titled = bold_layout
            title_para = titled.paragraphs[0]
            if span:
                band_hit = self._banded.get((id(title_para), span))
                if band_hit is not None and band_hit[0] is title_para:
                    title_layout = band_hit[1]
                else:
                    title_layout = self.baked_band_layout(title_para, span)
            else:
                title_layout = title_para
            inner = QRect(
                frame.left() + gutter,
                frame.top(),
                max(1, width - gutter - sort_pill_width),
                height,
            )
            origin = QPointF(inner.left() + self.TEXT_INSET_X, inner.top() + self.TEXT_INSET_Y)
            clip = inner.intersected(painter.clipBoundingRect().toAlignedRect()) if painter.hasClipping() else inner
            painter.save()
            painter.setClipRect(clip)
            title_layout.draw(painter, origin)
            for paragraph in titled.paragraphs[1:]:
                paragraph.draw(painter, origin)
            for guide in titled.line_guides:
                guide.paint(painter, origin)
            painter.restore()
            return
        if not running:
            variant = (
                rect.width(),
                rect.height(),
                selected,
                has_focus,
                is_active,
                hovered,
                wraps,
                vp_width,
                dpr,
                bg_rgba,
                disclosure,
                disc_hover,
                sort_pill,
                sort_hover,
            )
            bucket = self._row_images.get(rid)
            if bucket is not None and bucket[0] is row:
                cached = bucket[1].get(variant)
                if cached is not None:
                    self._row_images.move_to_end(rid)
                    image, cached_wraps = cached
                    draw_x = 0 if cached_wraps else rect.left()
                    if dpr != 1.0:
                        painter.save()
                        painter.scale(1.0 / dpr, 1.0 / dpr)
                        painter.drawImage(round(draw_x * dpr), round(rect.top() * dpr), image)
                        painter.restore()
                    else:
                        painter.drawImage(draw_x, rect.top(), image)
                    return
        else:
            variant = None
            bucket = None
        if not running:
            while self._row_image_count >= self.ROW_IMAGES_KEPT and self._row_images:
                evicted_id, evicted_bucket = self._row_images.popitem(last=False)
                self._row_image_count -= len(evicted_bucket[1])
                if evicted_id == rid:
                    bucket = None
        opaque = bg_rgba != 0
        image = QImage(
            max(1, round(width * dpr)),
            max(1, round(height * dpr)),
            QImage.Format.Format_RGB32 if opaque else QImage.Format.Format_ARGB32_Premultiplied,
        )
        if opaque:
            image.fill(QColor.fromRgba(bg_rgba))
        else:
            image.fill(Qt.GlobalColor.transparent)
        local_option = QStyleOptionViewItem(option)
        local_option.rect = QRect(0, 0, width, height)
        local_painter = QPainter(image)
        if dpr != 1.0:
            local_painter.scale(dpr, dpr)
        self._active_wave = RowWave(running, span, spinner)
        try:
            if gutter > 0:
                brush = item._painted_tone
                if brush is not None:
                    local_painter.fillRect(0, 0, width, height, brush)
                local_painter.save()
                local_painter.translate(gutter, 0)
                local_painter.setClipRect(0, 0, max(1, width - gutter), height)
                local_option.rect = QRect(0, 0, max(1, width - gutter), height)
                super().paint(local_painter, local_option, index)
                local_painter.restore()
                view.paint_disclosure_button(
                    local_painter,
                    view.disclosure_button_rect(QRect(0, 0, width, height)),
                    expanded=(disclosure == 2),
                    hovered=disc_hover,
                )
            else:
                super().paint(local_painter, local_option, index)
            if sort_pill:
                view.paint_sort_pill(
                    local_painter,
                    view.sort_pill_rect(item, QRect(0, 0, width, height)),
                    sort_pill,
                    hovered=sort_hover,
                )
        finally:
            self._active_wave = OUTSIDE_COLD_PAINT
            local_painter.end()
        if not running and variant is not None:
            if bucket is None or bucket[0] is not row:
                self._row_images[rid] = (row, {variant: (image, wraps)})
            else:
                bucket[1][variant] = (image, wraps)
                self._row_images.move_to_end(rid)
            self._row_image_count += 1
        if dpr != 1.0:
            painter.save()
            painter.scale(1.0 / dpr, 1.0 / dpr)
            painter.drawImage(round(frame.left() * dpr), round(frame.top() * dpr), image)
            painter.restore()
        else:
            painter.drawImage(frame.left(), frame.top(), image)

    def _build_row_chrome(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
        view,
        item,
        width: int,
        height: int,
        dpr: float,
        bg_rgba: int,
        gutter: int,
        disclosure: int,
        disc_hover: bool,
        sort_pill: str,
        sort_hover: bool,
    ) -> QImage:
        """Render the static background, QSS item chrome, disclosure chevron, and sort pill
        once per visual state so waving rows never re-run `CE_ItemViewItem` on animation ticks."""
        opaque = bg_rgba != 0
        image = QImage(
            max(1, round(width * dpr)),
            max(1, round(height * dpr)),
            QImage.Format.Format_RGB32 if opaque else QImage.Format.Format_ARGB32_Premultiplied,
        )
        if opaque:
            image.fill(QColor.fromRgba(bg_rgba))
        else:
            image.fill(Qt.GlobalColor.transparent)
        local_option = QStyleOptionViewItem(option)
        local_painter = QPainter(image)
        if dpr != 1.0:
            local_painter.scale(dpr, dpr)
        try:
            if gutter > 0:
                brush = item._painted_tone
                if brush is not None:
                    local_painter.fillRect(0, 0, width, height, brush)
                local_painter.save()
                local_painter.translate(gutter, 0)
                inner = QRect(0, 0, max(1, width - gutter), height)
                self.initStyleOption(local_option, index)
                local_option.rect = inner
                local_option.text = ""
                view.style().drawControl(
                    QStyle.ControlElement.CE_ItemViewItem, local_option, local_painter, view
                )
                local_painter.restore()
                view.paint_disclosure_button(
                    local_painter,
                    view.disclosure_button_rect(QRect(0, 0, width, height)),
                    expanded=(disclosure == 2),
                    hovered=disc_hover,
                )
            else:
                self.initStyleOption(local_option, index)
                local_option.rect = QRect(0, 0, width, height)
                local_option.text = ""
                view.style().drawControl(
                    QStyle.ControlElement.CE_ItemViewItem, local_option, local_painter, view
                )
            if sort_pill:
                view.paint_sort_pill(
                    local_painter,
                    view.sort_pill_rect(item, QRect(0, 0, width, height)),
                    sort_pill,
                    hovered=sort_hover,
                )
        finally:
            local_painter.end()
        return image

    def _laid_out_text(
        self, option: QStyleOptionViewItem, index: QModelIndex, selected: bool, width: int | None
    ) -> PreparedTextLayout:
        """Sidebar lines use their base font's line spacing, not a fallback glyph's box.

        A channel's symbols may select an emoji/symbol font while a thread's detail stays
        in the UI font. Those fallback metrics must not turn the channel into a tall card.
        Align both to the UI baseline and keep the same spacing for every text line.
        The inherited row cache retains this result; animation does no extra layout.
        """
        prepared = super()._laid_out_text(option, index, selected, width)
        paragraphs = []
        y = 0.0
        for source in prepared.paragraphs:
            paragraph = self.clone_layout(source)
            metrics = QFontMetricsF(paragraph.font())
            for number in range(paragraph.lineCount()):
                line = paragraph.lineAt(number)
                line.setPosition(QPointF(line.x(), y + metrics.ascent() - line.ascent()))
                y += metrics.lineSpacing()
            paragraphs.append(paragraph)
        return PreparedTextLayout(
            tuple(paragraphs), QSize(prepared.size.width(), ceil(y)), prepared.line_guides
        )

    def sizeHint(self, option: QStyleOptionViewItem, index):  # type: ignore[override]
        """Wave bolding and accent-band format ranges preserve `prepared.size`, so sizeHint
        reads the base prepared layout without building bold or banded QTextLayouts."""
        previous = self._active_wave
        self._active_wave = RowWave(False)
        try:
            return super().sizeHint(option, index)
        finally:
            self._active_wave = previous

    def text_inks(self, index):  # type: ignore[override]
        """Supply the moving accent-band FormatRange during cold `super().paint()` so the
        bold title is shaped once and never re-laid out for a band move."""
        wave = self._active_wave
        # The cold paint shapes the whole row, so the band is clipped only below, as before.
        return self.band_inks(wave.spans, max((end for _start, end in wave.spans), default=0)) if wave.running else ()

    def _with_spinner(
        self, layout: PreparedTextLayout, spinner: tuple[str, str],
    ) -> PreparedTextLayout:
        """Swap only the leading spinner glyph on the cached detail paragraph (`paragraphs[1]`),
        caching one `PreparedTextLayout` per `(layout, glyph)` so busy channels never mutate
        model data or re-shape their title on animation ticks."""
        base_glyph, active_glyph = spinner
        if not base_glyph or base_glyph == active_glyph:
            return layout
        if len(layout.paragraphs) < 2:
            return layout
        key = (id(layout), active_glyph)
        hit = self._spinner_layouts.get(key)
        if hit is not None and hit[0] is layout:
            return hit[1]
        detail = layout.paragraphs[1]
        detail_text = detail.text()
        if base_glyph not in detail_text:
            return layout
        if len(self._spinner_layouts) >= self.BANDED_KEPT:
            self._spinner_layouts.clear()
        cloned_detail = self.clone_layout(detail, text=detail_text.replace(base_glyph, active_glyph, 1))
        swapped = PreparedTextLayout(
            (layout.paragraphs[0], cloned_detail, *layout.paragraphs[2:]),
            layout.size,
            layout.line_guides,
        )
        self._spinner_layouts[key] = (layout, swapped)
        return swapped

    def _prepared_text(self, option, index) -> PreparedTextLayout:
        prepared = super()._prepared_text(option, index)
        if not self._active_wave.row_running(self.parent(), index):
            return prepared
        pid = id(prepared)
        kept = self.bold.get(pid)
        if kept is None or kept[0] is not prepared:
            kept = self.bold_titled(prepared)
        return self._with_spinner(kept[1], self._active_wave.spinner)

    def bold_titled(self, prepared: PreparedTextLayout) -> tuple[PreparedTextLayout, PreparedTextLayout, int]:
        """``prepared``, the same text with its title bold on the lines the title already
        had, and the title's length in characters."""
        kept = self.bold.get(id(prepared))
        if kept is not None and kept[0] is prepared:
            return kept
        if len(self.bold) >= self.KEPT:
            self.bold.clear()
        title, *rest = prepared.paragraphs
        font = QFont(title.font())
        font.setBold(True)
        bold = self.clone_layout(title, font=font)
        kept = self.bold[id(prepared)] = (
            prepared, PreparedTextLayout((bold, *rest), prepared.size, prepared.line_guides), len(title.text()))
        return kept
