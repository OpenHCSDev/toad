"""Qt's painting of the shared name wave (`toad.client.name_wave`).

A working thread's sidebar line and a busy tab's title wave through their names as the
TUI's do: the same `NAME_WAVE` frame, read from the app's one `AnimationClock` when the
line paints, its band covering the cells `BandCells` names, in the accent, the name bold
while it runs. Nothing here keeps a period, a phase or a timer of its own.
"""

from __future__ import annotations

from collections import OrderedDict
from math import ceil

import shiboken6
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QCursor, QFont, QImage, QPainter, QPixmap, QTextCharFormat, QTextLayout
from PySide6.QtWidgets import QLabel, QScrollArea, QStyle, QStyleOptionTab, QStyleOptionViewItem
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.shared.list_item_delegate import MultilinePreviewItemDelegate
from pyqt_reactive.widgets.shared.list_item_text_rendering import PreparedTextLayout
from pyqt_reactive.widgets.shared.tear_off_tab_widget import TearOffTabBar

from ui_theme.effects import Amount, Band, Effect

from toad.client import platform as toad_platform
from toad.client.name_wave import BandCells, NameWave, PaintedRowTone, TabWipe, TitleMarquee
from toad.motion import TAB_CLOSE, TAB_OPEN, TitleScroll, TransitionTarget
from toad.qt.hints import QtCallbackHintTarget, QtHintTargetSource
from toad.qt.widget_animation import WidgetAnimation


class QtWaveBandCache(BandCells):
    """Shared baked accent-band `QTextLayout` cache for Qt widgets waving a band across a bold
    title.

    Baking the band's `FormatRange` into `QTextLayout.setFormats` per `(base_layout, start, end)`
    lets `QTextLayout.draw(painter, origin)` take Qt's fast no-selections path (~2.4x faster than
    passing dynamic `selections` on every 60-120 Hz wave tick) while bounding cache entries."""

    KEPT = 256
    """How many base bold titles are kept; past it they are cleared."""
    BANDED_KEPT = 512
    """How many baked `(base_layout, start, end)` band layouts are kept; past it they are cleared."""

    def _init_wave_ink(self, accent: QColor) -> None:
        self.accent = accent
        self.accent_format = QTextCharFormat()
        self.accent_format.setForeground(accent)
        # Baked bold+accent QTextLayouts keyed by `(id(base), start, end)`.
        self._banded: dict[tuple[int, int, int], tuple[QTextLayout, QTextLayout]] = {}

    def _set_wave_accent(self, accent: QColor) -> None:
        self.accent = accent
        self.accent_format.setForeground(accent)
        self._banded.clear()

    @staticmethod
    def clone_layout(
        base: QTextLayout,
        *,
        font: QFont | None = None,
        extra_format: QTextLayout.FormatRange | None = None,
    ) -> QTextLayout:
        """Clone `base` onto the same line breaks with an optional bold font or extra format."""
        cloned = QTextLayout(base.text(), base.font() if font is None else font)
        cloned.setCacheEnabled(True)
        cloned.setTextOption(base.textOption())
        formats = list(base.formats())
        if extra_format is not None:
            formats.append(extra_format)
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

    def baked_band_layout(self, base: QTextLayout, span: tuple[int, int]) -> QTextLayout:
        """`base` with `span` baked into its `FormatRange`s, cached per `(base, start, end)`."""
        length = len(base.text())
        start, end = min(length, max(0, span[0])), min(length, max(0, span[1]))
        if start >= end:
            return base
        key = (id(base), start, end)
        hit = self._banded.get(key)
        if hit is not None and hit[0] is base:
            return hit[1]
        if len(self._banded) >= self.BANDED_KEPT:
            self._banded.clear()
        band = QTextLayout.FormatRange()
        band.start, band.length = start, end - start
        band.format = self.accent_format
        baked = self.clone_layout(base, extra_format=band)
        self._banded[key] = (base, baked)
        return baked


class QtNameWaveDelegate(QtWaveBandCache, MultilinePreviewItemDelegate):
    """The sidebar's row delegate: a line whose thread works (`SidebarItem.wave_span`) draws
    its title bold with the band's cells in the accent, as Textual's `ViewLabel` paints its
    first row. Other lines draw as pyqt-reactive prepares them.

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
        self._band_range = QTextLayout.FormatRange()
        self._band_range.format = self.accent_format
        self._band_inks = ((self._band_range,),)
        self._text_origin = QPointF(self.TEXT_INSET_X, self.TEXT_INSET_Y)
        self._view = self.parent()
        self._viewport = self._view.viewport()
        self._row_images: dict[
            int,
            tuple[
                object,
                dict[tuple[bool, tuple[int, int] | None, int, int, int, bool, int, float], tuple[QImage, bool]],
            ],
        ] = {}
        self._row_image_count = 0
        self._active_wave: tuple[object, tuple[int, int] | None] | None = None
        self._hover_highlights = toad_platform.host.input_modality.hover_highlights

    def _set_wave_accent(self, accent: QColor) -> None:
        super()._set_wave_accent(accent)
        self._band_range.format = self.accent_format
        self.bold.clear()
        self._row_images.clear()
        self._row_image_count = 0

    def forget_rows(self, *_changed) -> None:
        self._row_images.clear()
        self._row_image_count = 0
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
        span = item.painted_span if running else None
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
        wraps = row.wrap_mode.wrapped if row.wrap_mode is not None else view.wordWrap()
        bg_rgba = item._painted_rgba if item is not None else 0
        disclosure = item._disclosure_state if item is not None else 0
        disc_hover = disclosure > 0 and view._disclosure_active_item is item
        sort_pill = item._sort_pill_text if item is not None else ""
        sort_hover = bool(sort_pill) and view._sort_active_item is item
        variant = (
            running,
            span,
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
        frame = QRect(rect)
        if wraps:
            frame.setLeft(0)
            frame.setWidth(vp_width)
        width, height = frame.width(), frame.height()
        if width <= 0 or height <= 0:
            return
        if self._row_image_count >= self.BANDED_KEPT:
            self._row_images.clear()
            self._row_image_count = 0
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
        # Fast path for already-prepared plain sidebar rows whose only change is the moving wave
        # accent band: paint native item chrome and draw the already-shaped bold PreparedTextLayout
        # with `inks` (zero re-layout, zero super().paint/initStyleOption/enum overhead).
        gutter = view._cached_disclosure_gutter if disclosure > 0 else 0
        text_width = max(1, (vp_width - gutter) - self.TEXT_INSET_X * 2) if wraps else None
        prepared = (
            row.texts.get((selected, text_width))
            if (running and row.scheme is None and row.leading_marker is None and not row.disclosure)
            else None
        )
        kept_bold = self.bold.get(id(prepared)) if prepared is not None else None
        if kept_bold is not None and kept_bold[0] is prepared:
            titled, length = kept_bold[1], kept_bold[2]
            inks: tuple = ()
            if span is not None:
                start = min(length, max(0, span[0]))
                end = min(length, max(0, span[1]))
                if start < end:
                    self._band_range.start = start
                    self._band_range.length = end - start
                    inks = self._band_inks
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
                    local_painter.setClipRect(inner)
                    titled.paint(local_painter, self._text_origin, inks)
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
                    local_painter.setClipRect(local_option.rect)
                    titled.paint(local_painter, self._text_origin, inks)
                if sort_pill:
                    view.paint_sort_pill(
                        local_painter,
                        view.sort_pill_rect(item, QRect(0, 0, width, height)),
                        sort_pill,
                        hovered=sort_hover,
                    )
            finally:
                local_painter.end()
        else:
            self._active_wave = (running, span)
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
                self._active_wave = None
                local_painter.end()
        if bucket is None or bucket[0] is not row:
            self._row_images[rid] = (row, {variant: (image, wraps)})
        else:
            bucket[1][variant] = (image, wraps)
        self._row_image_count += 1
        if dpr != 1.0:
            painter.save()
            painter.scale(1.0 / dpr, 1.0 / dpr)
            painter.drawImage(round(frame.left() * dpr), round(frame.top() * dpr), image)
            painter.restore()
        else:
            painter.drawImage(frame.left(), frame.top(), image)

    def sizeHint(self, option: QStyleOptionViewItem, index):  # type: ignore[override]
        """Wave bolding and accent-band format ranges preserve `prepared.size`, so sizeHint
        reads the base prepared layout without building bold or banded QTextLayouts."""
        previous = self._active_wave
        self._active_wave = (False, None)
        try:
            return super().sizeHint(option, index)
        finally:
            self._active_wave = previous

    def text_inks(self, index):  # type: ignore[override]
        """Supply the moving accent-band FormatRange during cold `super().paint()` so the
        bold title is shaped once and never re-laid out for a band move."""
        if self._active_wave is None:
            return ()
        running, span = self._active_wave
        if not running or span is None:
            return ()
        start, end = max(0, span[0]), max(0, span[1])
        if start >= end:
            return ()
        self._band_range.start = start
        self._band_range.length = end - start
        return self._band_inks

    def _prepared_text(self, option, index) -> PreparedTextLayout:
        prepared = super()._prepared_text(option, index)
        if self._active_wave is not None:
            running, _span = self._active_wave
        else:
            item = self.parent().itemFromIndex(index)
            running = item is not None and item.wave_active
        if not running:
            return prepared
        pid = id(prepared)
        kept = self.bold.get(pid)
        if kept is None or kept[0] is not prepared:
            kept = self.bold_titled(prepared)
        return kept[1]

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


class QtClockedWave(NameWave):
    """A name wave on the app's animation clock: the animation it holds is the running wave.
    A leaf says which clock that is and what a frame repaints."""

    animation = None
    wave_active = False

    def wave_clock(self):
        """The app's animation clock, as this wave's owner reaches it."""
        raise NotImplementedError

    def wave_visible(self) -> bool:
        """Whether this wave's widget is currently shown on screen."""
        raise NotImplementedError

    @property
    def animation_visible(self) -> bool:
        return self.wave_visible()

    def wave_running(self) -> bool:
        return self.animation is not None

    def start_wave(self) -> None:
        self.animation = self.wave_clock().start(self.name_wave, self)
        self.wave_active = True

    def stop_wave(self) -> None:
        if self.animation is not None:
            self.animation.stop()
            self.animation = None
        self.wave_active = False
        self.wave_frame_drawn()  # no band now: the idle line, if a band was drawn

    def repaint(self) -> None:
        """The clock's frame (`AnimationTarget.repaint`)."""
        self.wave_frame_drawn()

    def wave_frame(self) -> Band:
        """The shared name-wave band at the app clock's current frame."""
        if self.animation is None:
            raise RuntimeError("An idle name has no working frame")
        return self.animation.frame()


class QtTabWave(QtClockedWave):
    """One tab title's wave, on the app's clock; the tab bar repaints the tab with it."""

    def __init__(self, bar: QtSessionTabBar, mode: str) -> None:
        self.bar, self.mode = bar, mode

    def wave_clock(self):
        return self.bar.clock

    def wave_visible(self) -> bool:
        return self.bar.is_tab_visible(self.mode)

    def wave_cells(self) -> tuple[int, int] | None:
        return self.bar.wave_span(self)

    def repaint_wave(self) -> None:
        self.bar.repaint_tab(self.mode)


class TabTransition(WidgetAnimation, TransitionTarget):
    """A tab-bar transition, seen while its ``bar`` is and stopped when its bar is destroyed."""

    bar: QtSessionTabBar

    def start_on_bar(self, effect: Effect[Amount]) -> None:
        self.bind_widget(self.bar, self.bar.clock)
        self.start_transition(self.bar.clock, effect)


class TabGrowth(TabTransition):
    """A tab that just opened, widening from nothing on the shared clock (``TAB_OPEN``)."""

    def __init__(self, bar: QtSessionTabBar, mode: str) -> None:
        self.bar, self.mode, self.share = bar, mode, 0.0
        self.start_on_bar(TAB_OPEN)

    def apply_amount(self, amount: float) -> None:
        self.share = amount
        self.bar.relayout()

    def land(self) -> None:
        self.bar.growing.pop(self.mode, None)
        self.bar.relayout()


class TabGhost(TabTransition):
    """A tab that just closed, as it last looked, narrowing to nothing where it stood
    (``TAB_CLOSE``): the bar has already dropped it, so its neighbours take its place."""

    def __init__(self, bar: QtSessionTabBar, rect: QRect, picture: QPixmap) -> None:
        self.bar, self.rect = bar, rect
        self.picture = QLabel(bar)
        self.picture.setWindowFlags(Qt.WindowType.Widget)
        self.picture.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.picture.setScaledContents(True)
        self.picture.setPixmap(picture)
        self.picture.setGeometry(rect)
        self.picture.show()
        self.picture.raise_()
        self.start_on_bar(TAB_CLOSE)

    def apply_amount(self, amount: float) -> None:
        width = round(self.rect.width() * amount)
        self.picture.setGeometry(self.rect.x() + (self.rect.width() - width) // 2,
                                 self.rect.y(), width, self.rect.height())

    def land(self) -> None:
        self.picture.deleteLater()


# What a title draws before its first marquee tick: the start of its text. Read, never advanced.
RESTING_TITLE = TitleScroll(cycle_start=0.0)


class QtTabMarquee(TitleMarquee):
    """One shared banner-scroll animation for all overflowing tabs on a `QtSessionTabBar`."""

    def __init__(self, bar: QtSessionTabBar) -> None:
        self.bar = bar
        self.animation = None
        self.scrolls: dict[object, TitleScroll] = {}

    @property
    def animation_visible(self) -> bool:
        return shiboken6.isValid(self.bar) and self.bar.isVisible()

    def marquee_running(self) -> bool:
        return self.animation is not None

    def start_marquee(self) -> None:
        self.scrolls.clear()
        self.animation = self.bar.clock.start(self.marquee_effect, self)

    def stop_marquee(self) -> None:
        if self.animation is not None:
            self.animation.stop()
            self.animation = None
        self.scrolls.clear()

    def marquee_elapsed(self) -> float:
        return 0.0 if self.animation is None else self.animation.frame().value

    def repaint(self) -> None:
        """Compute marquee offsets once per tick and repaint only overflowing tabs that moved."""
        self.bar._repaint_marquee_tabs(self.scrolls)


class QtTabWipe(WidgetAnimation, TabWipe):
    """The chosen tab's underline wipe (`ui_theme.effects.TAB_WIPE`) on the shared clock."""

    UNDERLINE_HEIGHT = 2

    def __init__(self, bar: QtSessionTabBar) -> None:
        self.bar = bar
        self.animation = None
        self.index: int = -1
        self.bind_widget(bar, bar.clock)

    def start_wipe(self, index: int) -> None:
        self.stop_wipe()
        if index < 0 or not self.bar.clock.enabled or not self.bar.isVisible():
            return
        self.index = index
        self.animation = self.bar.clock.start(self.wipe_effect, self)

    def stop_wipe(self) -> None:
        if self.animation is not None:
            self.animation.stop()
            self.animation = None
        self.index = -1

    def active_band(self, index: int) -> Band | None:
        if self.animation is None or index != self.index:
            return None
        if self.animation.finished:
            self.animation = None
            self.index = -1
            return None
        return self.animation.frame()

    def repaint(self) -> None:
        if not self.widget_alive or self.index < 0 or self.index >= self.bar.count():
            self.stop_wipe()
            return
        geometry = self.bar._ensure_tab_geometry()
        if self.index < len(geometry):
            rect = geometry[self.index][0]
            if rect.isValid():
                vis_left, vis_right = self.bar._visible_x_range()
                if rect.right() >= vis_left and rect.left() <= vis_right:
                    self.bar.update(QRect(rect.left(), rect.bottom() - self.UNDERLINE_HEIGHT,
                                          rect.width(), self.UNDERLINE_HEIGHT + 1))
        if self.animation is not None and self.animation.finished:
            self.animation = None
            self.index = -1


class QtSessionTabBar(QtWaveBandCache, QtHintTargetSource, TearOffTabBar, metaclass=PyQtWidgetMeta):
    """The workspace's tab bar: compact tabs sized to their title up to a width cap so at least
    three tabs fit across Android's tab strip, with overflowing titles scrolling like a banner
    on the shared `AnimationClock` and busy tabs waving in the theme accent."""

    def primary_hint_targets(self, host):
        if not self.isVisible() or not self.isEnabled():
            return ()
        targets = []
        vis = self.visibleRegion().boundingRect()
        for index in range(self.count()):
            rect = self.tabRect(index)
            if not rect.intersects(vis):
                continue
            x, y = self.hint_anchor(self, host, QPoint(rect.left() + 2, rect.top() + 2))
            targets.append(QtCallbackHintTarget(self, x, y, lambda i=index: self.tabBarClicked.emit(i)))
        return targets

    def context_hint_targets(self, host):
        if not self.isVisible() or not self.isEnabled():
            return ()
        targets = []
        vis = self.visibleRegion().boundingRect()
        for index in range(self.count()):
            rect = self.tabRect(index)
            if not rect.intersects(vis):
                continue
            x, y = self.hint_anchor(self, host, QPoint(rect.left() + 2, rect.top() + 2))
            center = rect.center()
            targets.append(
                QtCallbackHintTarget(self, x, y, lambda pt=center: self.customContextMenuRequested.emit(pt))
            )
        return targets

    padding_cells = 1
    TAB_GAP = 3
    """Inter-tab right margin (px); read by both the tab stylesheet and `_make_close_button`
    so the close button sits cleanly inside the painted tab without dead padding."""
    TAB_PAD_LEFT = 5
    TAB_PAD_RIGHT = 1
    TAB_TEXT_CLOSE_GAP = 1
    MAX_TITLE_CHARS = 16
    MIN_VISIBLE_TABS = 3

    TITLE_IMAGES_KEPT = 512
    """How many title pictures are kept (LRU-evicted); sized to cover multiple waving tabs
    across their band spans without clearing the cache mid-cycle."""

    def __init__(self, clock, accent: QColor, ink: QColor, inactive_ink: QColor | None = None) -> None:
        super().__init__()
        self.clock, self.ink = clock, ink
        self.inactive_ink = ink if inactive_ink is None else inactive_ink
        self.bar_bg = QColor(0, 0, 0)
        self.close_idle = QColor(self.inactive_ink)
        self.close_hover = QColor(self.ink)
        self.close_hover_bg = QColor(self.bar_bg)
        self._init_wave_ink(accent)
        self.lines: dict[tuple[str, bool], QTextLayout] = {}
        self._shown_titles: dict[tuple[int, str, int], tuple[QRect, str]] = {}
        self._tab_chrome: dict[tuple, QImage] = {}
        self._title_images: OrderedDict[tuple[int, int, float], tuple[QTextLayout, QImage]] = OrderedDict()
        self.waves: dict[str, QtTabWave] = {}
        self.growing: dict[str, TabGrowth] = {}
        self.marquee = QtTabMarquee(self)
        self.wipe = QtTabWipe(self)
        self._marquee_targets: list[tuple[object, QRect, float]] = []
        self._marquee_active_keys: set[object] = set()
        self._marquee_dirty = True
        self.currentChanged.connect(self._on_current_tab_changed)
        self.destroyed.connect(lambda *_: (self.marquee.stop_marquee(), self.wipe.stop_wipe()))
        self._strip_width = 0
        self._scale_percent = 100
        self._hover_highlights = toad_platform.host.input_modality.hover_highlights
        self._line_metrics: dict[int, tuple[QTextLayout, float, float]] = {}
        self._pressed_close_index = -1
        self._hovered_close_index = -1
        self._shown_on_screen = False
        self._tab_geometry: tuple[tuple[QRect, QRect, str, object], ...] | None = None
        self._mode_index: dict[str, int] | None = None
        self._mode_x_bounds: dict[str, tuple[int, int]] | None = None
        self._visible_x: tuple[int, int] | None = None
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        if self._hover_highlights:
            self.setMouseTracking(True)

    def _on_current_tab_changed(self, index: int) -> None:
        self._marquee_dirty = True
        self.wipe.start_wipe(index)

    def _invalidate_tab_geometry(self) -> None:
        self._shown_titles.clear()
        self._tab_geometry = None
        self._mode_index = None
        self._mode_x_bounds = None
        self._visible_x = None

    def apply_scale(self, percent: int) -> None:
        """Rescale tab chrome dimensions, close buttons, and cached tab renders."""
        self._scale_percent = max(50, min(200, int(percent)))
        self._invalidate_tab_geometry()
        self._tab_chrome.clear()
        self.lines.clear()
        self._line_metrics.clear()
        self._title_images.clear()
        self._banded.clear()
        self.relayout()
        self._sync_marquee()
        self.update()

    def scaled_tab_gap(self) -> int:
        return max(1, round(self.TAB_GAP * self._scale_percent / 100.0))

    def _scaled_pad_left(self) -> int:
        return max(2, round(self.TAB_PAD_LEFT * self._scale_percent / 100.0))

    def _scaled_pad_right(self) -> int:
        return max(1, round(self.TAB_PAD_RIGHT * self._scale_percent / 100.0))

    def set_colours(
        self,
        accent: QColor,
        ink: QColor,
        inactive_ink: QColor | None = None,
        *,
        bar_bg: QColor | None = None,
        close_idle: QColor | None = None,
        close_hover: QColor | None = None,
        close_hover_bg: QColor | None = None,
    ) -> None:
        self.ink = ink
        self.inactive_ink = ink if inactive_ink is None else inactive_ink
        if bar_bg is not None:
            self.bar_bg = bar_bg
        self.close_idle = QColor(self.inactive_ink) if close_idle is None else close_idle
        self.close_hover = QColor(self.ink) if close_hover is None else close_hover
        self.close_hover_bg = QColor(self.bar_bg) if close_hover_bg is None else close_hover_bg
        self._set_wave_accent(accent)
        self._tab_chrome.clear()
        self._title_images.clear()
        self.update()

    def sync_strip_width(self, width: int) -> None:
        """Keep the 3-tab width cap synced with the visible tab strip viewport width."""
        width = max(0, int(width))
        if width == self._strip_width:
            return
        self._strip_width = width
        self._invalidate_tab_geometry()
        self._tab_chrome.clear()
        self.relayout()
        self._sync_marquee()

    def _strip_viewport_width(self) -> int:
        if self._strip_width > 0:
            return self._strip_width
        parent = self.parentWidget()
        if parent is not None and isinstance(parent.parentWidget(), QScrollArea) and parent.width() > 0:
            return parent.width()
        return 0

    def _close_slot_metrics(self) -> tuple[int, int, int]:
        """(button_width_px, button_height_px, slot_width_px) for the right-side close button.
        Scales proportionally with UI zoom while staying tight around `×`."""
        fm = self.fontMetrics()
        min_h = max(14, round(24 * self._scale_percent / 100.0))
        min_w = max(12, round(18 * self._scale_percent / 100.0))
        pad_w = max(4, round(10 * self._scale_percent / 100.0))
        height = max(min_h, fm.height() + 2)
        width = max(min_w, ceil(fm.horizontalAdvance("×")) + pad_w)
        return width, height, width + self.scaled_tab_gap()

    def _tab_chrome_width(self) -> int:
        """Horizontal non-text pixels per tab: left pad + text/close gap + close slot + right pad."""
        _btn_w, _btn_h, slot_w = self._close_slot_metrics()
        return self._scaled_pad_left() + self.TAB_TEXT_CLOSE_GAP + slot_w + self._scaled_pad_right()

    def _max_tab_width(self) -> int:
        """Maximum width (px) for one tab: bounded by `MAX_TITLE_CHARS` and by 1/3 of the
        visible tab strip so narrow screens (Android) generally show at least three tabs."""
        fm = self.fontMetrics()
        avg_char = max(1, fm.averageCharWidth())
        chrome = self._tab_chrome_width()
        min_width = chrome + 4 * avg_char
        char_cap = chrome + self.MAX_TITLE_CHARS * avg_char
        strip_w = self._strip_viewport_width()
        if strip_w > 0:
            return max(min_width, min(char_cap, strip_w // self.MIN_VISIBLE_TABS))
        return char_cap

    def show_tabs(self, entries: list[tuple[str, str]]) -> bool:
        """Draw ``entries`` (title, mode) as the bar's tabs; whether anything changed. The same
        tabs in the same order only retitle the ones whose title changed, as Textual's tab
        strip reconciles its labels: rebuilding every tab relaid and repainted the bar on each
        sidebar observation (Tristan's phone, a burst of arrivals, 2026-11-18). Otherwise,
        compared with what the bar showed: a mode that is new grows in, a mode that is gone
        leaves a shrinking picture of itself. The first drawing, a restore, appears at once."""
        current = [(self.tabText(index), self.tabData(index)) for index in range(self.count())]
        if current == entries:
            return False
        self._invalidate_tab_geometry()
        if [mode for _, mode in current] == [mode for _, mode in entries]:
            for index, (title, _) in enumerate(entries):
                if current[index][0] != title:
                    self.setTabText(index, title)
            self._sync_marquee()
            return True
        shown = {self.tabData(index): self.tabRect(index) for index in range(self.count())}
        modes = {mode for _, mode in entries}
        moving = bool(shown) and self.clock.enabled and self.isVisible()
        leaving = [(rect, self.grab(rect)) for mode, rect in shown.items()
                   if moving and mode not in modes and rect.isValid()]
        # Reconcile in-place with updates paused so batch-restoring or reordering tabs
        # skips intermediate Qt layouts/repaints and preserves existing close buttons.
        updates_were_enabled = self.updatesEnabled()
        if updates_were_enabled:
            self.setUpdatesEnabled(False)
        try:
            for index in range(self.count() - 1, -1, -1):
                if self.tabData(index) not in modes:
                    self.removeTab(index)
            for target_index, (title, mode) in enumerate(entries):
                existing_index = next(
                    (i for i in range(target_index, self.count()) if self.tabData(i) == mode),
                    None,
                )
                if existing_index is None:
                    index = self.insertTab(target_index, title)
                    self.setTabData(index, mode)
                else:
                    if existing_index != target_index:
                        self.moveTab(existing_index, target_index)
                    if self.tabText(target_index) != title:
                        self.setTabText(target_index, title)
        finally:
            if updates_were_enabled:
                self.setUpdatesEnabled(True)
        self._invalidate_tab_geometry()
        if moving:
            for mode in modes - set(shown):
                self.growing[mode] = TabGrowth(self, mode)
        for rect, picture in leaving:
            TabGhost(self, rect, picture)
        self._sync_marquee()
        return True

    def _close_button_rect(self, tab_rect: QRect) -> QRect:
        """Hit/paint rectangle for the painted `×` close button inside `tab_rect`."""
        btn_w, btn_h, _slot_w = self._close_slot_metrics()
        right = tab_rect.right() - self._scaled_pad_right() - self.scaled_tab_gap()
        left = right - btn_w + 1
        top = tab_rect.top() + (tab_rect.height() - btn_h) // 2
        return QRect(left, top, btn_w, btn_h)

    def _close_tab_at(self, pos: QPoint) -> int:
        index = self.tabAt(pos)
        if index >= 0 and self._close_button_rect(self.tabRect(index)).contains(pos):
            return index
        return -1

    def _visible_rect(self) -> QRect:
        """Visible rectangle of this tab bar in local coordinates without C++ `QRegion` math."""
        parent = self.parentWidget()
        if parent is not None:
            pos = self.pos()
            return QRect(-pos.x(), -pos.y(), parent.width(), parent.height())
        return self.rect()

    def _visible_x_range(self) -> tuple[int, int]:
        """Cached horizontal visible bounds `(vis_left, vis_right)` in local tab-bar pixels.
        Invalidated on `moveEvent` (scroll area pan), `resizeEvent`, `sync_strip_width`,
        `tabLayoutChange`, and `showEvent`, eliminating per-tick C++ `parentWidget`/`pos` calls."""
        cached = self._visible_x
        if cached is not None:
            return cached
        vis = self._visible_rect()
        bounds = (vis.left(), vis.right())
        if vis.width() > 0:
            self._visible_x = bounds
        return bounds

    def _ensure_tab_geometry(self) -> tuple[tuple[QRect, QRect, str, object], ...]:
        """Snapshot every tab's `(tab_rect, title_rect, text, mode)` plus mode lookups once per
        layout so 120 Hz `is_tab_visible`, `repaint_tab`, `wave_span`, and `paintEvent` make
        zero C++ `tabRect`/`tabText`/`tabData` round-trips."""
        cached = self._tab_geometry
        if cached is not None:
            return cached
        count = self.count()
        _btn_w, _btn_h, slot_w = self._close_slot_metrics()
        pad_left = self._scaled_pad_left()
        pad_right = self._scaled_pad_right()
        right_trim = slot_w + pad_right + self.TAB_TEXT_CLOSE_GAP
        geometry: list[tuple[QRect, QRect, str, object]] = []
        mapping: dict[str, int] = {}
        x_bounds: dict[str, tuple[int, int]] = {}
        for index in range(count):
            tab_rect = self.tabRect(index)
            text = self.tabText(index)
            mode = self.tabData(index)
            left = tab_rect.left() + pad_left
            right = max(left, tab_rect.right() - right_trim)
            title_rect = QRect(left, tab_rect.top(), max(0, right - left + 1), tab_rect.height())
            geometry.append((tab_rect, title_rect, text, mode))
            if isinstance(mode, str):
                mapping[mode] = index
                x_bounds[mode] = (title_rect.left(), title_rect.right())
        result = tuple(geometry)
        self._tab_geometry = result
        self._mode_index = mapping
        self._mode_x_bounds = x_bounds
        return result

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            pos = event.position().toPoint()
            close_index = self._close_tab_at(pos)
            if close_index >= 0:
                self._pressed_close_index = close_index
                event.accept()
                return
        self._pressed_close_index = -1
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._pressed_close_index >= 0:
            event.accept()
            return
        if self._hover_highlights:
            hovered = self._close_tab_at(event.position().toPoint())
            if hovered != self._hovered_close_index:
                old = self._hovered_close_index
                self._hovered_close_index = hovered
                if 0 <= old < self.count():
                    self.update(self.tabRect(old))
                if 0 <= hovered < self.count():
                    self.update(self.tabRect(hovered))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if self._pressed_close_index >= 0 and event.button() == Qt.MouseButton.LeftButton:
            pressed = self._pressed_close_index
            self._pressed_close_index = -1
            if 0 <= pressed < self.count() and self._close_tab_at(event.position().toPoint()) == pressed:
                self.tabCloseRequested.emit(pressed)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._hovered_close_index >= 0:
            old = self._hovered_close_index
            self._hovered_close_index = -1
            if 0 <= old < self.count():
                self.update(self.tabRect(old))
        super().leaveEvent(event)

    def relayout(self) -> None:
        """Lay the tabs out again with the growing tabs' current widths."""
        self._invalidate_tab_geometry()
        self.setIconSize(self.iconSize())

    def _grown(self, index: int, hint: QSize) -> QSize:
        growth = self.growing.get(self.tabData(index))
        if growth is not None:
            hint.setWidth(round(hint.width() * growth.share))
        return hint

    def _compact_tab_size(self, index: int, base: QSize) -> QSize:
        text = self.tabText(index)
        text_w = ceil(self.title_line(text, bold=True).lineAt(0).naturalTextWidth())
        _btn_w, btn_h, _slot_w = self._close_slot_metrics()
        width = min(self._max_tab_width(), self._tab_chrome_width() + max(8, text_w))
        height = max(btn_h + 6, base.height())
        return QSize(width, height)

    def tabSizeHint(self, index: int) -> QSize:  # type: ignore[override]
        return self._grown(index, self._compact_tab_size(index, super().tabSizeHint(index)))

    def minimumTabSizeHint(self, index: int) -> QSize:  # type: ignore[override]
        return self._grown(index, self._compact_tab_size(index, super().minimumTabSizeHint(index)))

    def follow_tabs(self, tabs) -> None:
        """Each open tab's wave follows its busy state; a closed tab's stops."""
        for mode in set(self.waves) - {tab.mode_name for tab in tabs}:
            self.waves.pop(mode).stop_wave()
        for tab in tabs:
            self.waves.setdefault(tab.mode_name, QtTabWave(self, tab.mode_name)).follow_activity(tab.busy)

    def _mode_to_index(self) -> dict[str, int]:
        if self._mode_index is None:
            self._ensure_tab_geometry()
        return self._mode_index  # type: ignore[return-value]

    def tab_of(self, mode: str) -> int:
        """The index of the tab showing ``mode``, or -1 when the bar shows none."""
        return self._mode_to_index().get(mode, -1)

    def is_tab_visible(self, mode: str) -> bool:
        """Whether ``mode``'s tab is currently visible inside the tab strip viewport."""
        if not self._shown_on_screen:
            return False
        if self._mode_x_bounds is None:
            self._ensure_tab_geometry()
        bounds = self._mode_x_bounds.get(mode)  # type: ignore[union-attr]
        if bounds is None:
            return False
        vis_left, vis_right = self._visible_x_range()
        return bounds[1] >= vis_left and bounds[0] <= vis_right

    def repaint_tab(self, mode: str) -> None:
        """Paint the title of the one tab showing ``mode``; the others' pixels stand, and so do
        this tab's own edges and close button, which its wave never changes."""
        index = self.tab_of(mode)
        if index >= 0:
            rect = self._ensure_tab_geometry()[index][1]
            vis_left, vis_right = self._visible_x_range()
            if rect.right() >= vis_left and rect.left() <= vis_right:
                self.update(rect)

    def _cached_title(self, index: int) -> tuple[QRect, str]:
        """Cached text rectangle and full title for ``index``; derived directly from `tabRect`
        and the close-button slot so Fusion's extra `SE_TabBarTabText` gap never clips early."""
        geometry = self._ensure_tab_geometry()
        if 0 <= index < len(geometry):
            _tab_rect, title_rect, text, _mode = geometry[index]
            return title_rect, text
        return QRect(), ""

    def shown_title(self, index: int) -> tuple[QStyleOptionTab, QRect, str]:
        """A tab's style option, the rectangle its title draws in, and its title."""
        option = QStyleOptionTab()
        self.initStyleOption(option, index)
        rect, text = self._cached_title(index)
        return option, rect, text

    def _tab_overflows(self, index: int) -> bool:
        rect, text = self._cached_title(index)
        if rect.width() <= 0 or not text:
            return False
        mode = self._ensure_tab_geometry()[index][3]
        wave = self.waves.get(mode)
        bold = (index == self.currentIndex()) or (wave is not None and wave.name_bold())
        return self.title_line(text, bold=bold).lineAt(0).naturalTextWidth() > rect.width() + 0.5

    def _rebuild_marquee_targets(self) -> list[tuple[object, QRect, float]]:
        targets: list[tuple[object, QRect, float]] = []
        active_keys: set[object] = set()
        current_index = self.currentIndex()
        waves = self.waves
        for index, (_tab_rect, rect, text, mode) in enumerate(self._ensure_tab_geometry()):
            if rect.width() <= 0 or not text:
                continue
            wave = waves.get(mode)
            bold = (index == current_index) or (wave is not None and wave.name_bold())
            full_w = self.title_line(text, bold=bold).lineAt(0).naturalTextWidth()
            if full_w > rect.width() + 0.5:
                key = index if mode is None else mode
                targets.append((key, rect, full_w))
                active_keys.add(key)
        self._marquee_targets = targets
        self._marquee_active_keys = active_keys
        self._marquee_dirty = False
        return targets

    def _sync_marquee(self) -> None:
        self._marquee_dirty = True
        if not self.isVisible():
            return
        targets = self._rebuild_marquee_targets()
        self.marquee.follow_overflow(bool(targets))

    def _repaint_marquee_tabs(self, scrolls: dict[object, TitleScroll]) -> None:
        targets = self._rebuild_marquee_targets() if self._marquee_dirty else self._marquee_targets
        if not targets:
            scrolls.clear()
            self.marquee.follow_overflow(False)
            return
        elapsed = self.marquee.marquee_elapsed()
        effect = self.marquee.marquee_effect
        vis_left, vis_right = self._visible_x_range()
        active_keys = self._marquee_active_keys
        if len(scrolls) > len(active_keys):
            for stale in [k for k in scrolls if k not in active_keys]:
                scrolls.pop(stale, None)
        for key, rect, full_w in targets:
            if rect.right() < vis_left or rect.left() > vis_right:
                continue
            if scrolls.setdefault(key, TitleScroll(elapsed)).advance(effect, elapsed, full_w):
                self.update(rect)  # the title moves; its tab and close button do not

    def wave_span(self, wave: QtTabWave) -> tuple[int, int] | None:
        """The band's cells over the title of the tab ``wave`` runs in, padding included."""
        index = self.tab_of(wave.mode)
        if index < 0:
            return None
        shown = self._ensure_tab_geometry()[index][2]
        return self.band_cells(wave.wave_frame(), len(shown) + 2 * self.padding_cells)

    def _tab_chrome_image(
        self, index: int, tab_rect: QRect, chrome_key: tuple, dpr: float, *, close_hovered: bool
    ) -> QImage:
        """Cache each tab's opaque QSS background + painted `×` close glyph at 1:1 device pixels
        so scrolling, waves, and marquees blit one `Format_RGB32` image via `memcpy` with zero
        child `QToolButton` widgets and zero `qt_scale_image_32bit` blending."""
        cached = self._tab_chrome.get(chrome_key)
        if cached is not None:
            return cached
        if len(self._tab_chrome) >= 48:
            self._tab_chrome.clear()
        option = QStyleOptionTab()
        self.initStyleOption(option, index)
        image = QImage(
            max(1, round(tab_rect.width() * dpr)),
            max(1, round(tab_rect.height() * dpr)),
            QImage.Format.Format_RGB32,
        )
        image.fill(self.bar_bg)
        option.text = ""
        option.rect = QRect(0, 0, tab_rect.width(), tab_rect.height())
        drawing = QPainter(image)
        if dpr != 1.0:
            drawing.scale(dpr, dpr)
        self.style().drawControl(QStyle.ControlElement.CE_TabBarTab, option, drawing, self)
        close_rect = self._close_button_rect(option.rect)
        if close_hovered:
            drawing.fillRect(close_rect, self.close_hover_bg)
        close_font = QFont(self.font())
        close_font.setBold(True)
        drawing.setFont(close_font)
        drawing.setPen(self.close_hover if close_hovered else self.close_idle)
        drawing.drawText(close_rect, Qt.AlignmentFlag.AlignCenter, "×")
        drawing.end()
        self._tab_chrome[chrome_key] = image
        return image

    def paintEvent(self, event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        dpr = painter.device().devicePixelRatioF()
        dirty = event.region()  # its bounding box spans the untouched tabs between two dirty ones
        dirty_box = dirty.boundingRect()
        dirty_left = dirty_box.left()
        dirty_right = dirty_box.right()
        geometry = self._ensure_tab_geometry()
        count = len(geometry)
        if count == 0:
            painter.fillRect(dirty_box, self.bar_bg)
            return
        current_index = self.currentIndex()
        hover_index = (
            self.tabAt(self.mapFromGlobal(QCursor.pos()))
            if self._hover_highlights and self.underMouse()
            else -1
        )
        hovered_close = self._hovered_close_index if self._hover_highlights else -1
        tab_chrome = self._tab_chrome
        lines = self.lines
        banded = self._banded
        waves = self.waves
        scrolls = self.marquee.scrolls
        gap = self.marquee.marquee_effect.gap
        pad_cells = self.padding_cells
        any_overflow = False
        multi_dirty = dirty.rectCount() > 1
        last_tab_right = geometry[count - 1][0].right()
        if dirty_right > last_tab_right:
            painter.fillRect(
                QRect(max(dirty_left, last_tab_right + 1), dirty_box.top(),
                      dirty_right - max(dirty_left, last_tab_right + 1) + 1, dirty_box.height()),
                self.bar_bg,
            )
        inv_dpr = 1.0 / dpr if dpr != 1.0 else 1.0
        for index, (tab_rect, rect, shown, mode) in enumerate(geometry):
            tab_left = tab_rect.left()
            tab_right = tab_rect.right()
            if tab_right < dirty_left:
                continue
            if tab_left > dirty_right:
                break
            if multi_dirty and not dirty.intersects(tab_rect):
                # A wave or marquee repaints its own tab: untouched tabs skip all layout work.
                continue
            tab_w = tab_rect.width()
            tab_top = tab_rect.top()
            selected = index == current_index
            hovered = index == hover_index
            close_hovered = index == hovered_close
            pos_tag = 0 if count == 1 else (1 if index == 0 else (2 if index == count - 1 else 3))
            adj_selected = 1 if index + 1 == current_index else (2 if index - 1 == current_index else 0)
            chrome_key = (tab_w, tab_rect.height(), selected, hovered, close_hovered, pos_tag, adj_selected, dpr)
            chrome = tab_chrome.get(chrome_key)
            if chrome is None:
                chrome = self._tab_chrome_image(index, tab_rect, chrome_key, dpr, close_hovered=close_hovered)
            sub_left = dirty_left if dirty_left > tab_left else tab_left
            sub_right = dirty_right if dirty_right < tab_right else tab_right
            sub_top = dirty_box.top() if dirty_box.top() > tab_top else tab_top
            sub_bottom = dirty_box.bottom() if dirty_box.bottom() < tab_rect.bottom() else tab_rect.bottom()
            if dpr != 1.0:
                painter.save()
                painter.scale(inv_dpr, inv_dpr)
                dx = round(sub_left * dpr)
                dy = round(sub_top * dpr)
                sx = round((sub_left - tab_left) * dpr)
                sy = round((sub_top - tab_top) * dpr)
                sw = min(chrome.width() - sx, max(1, round((sub_right - sub_left + 1) * dpr)))
                sh = min(chrome.height() - sy, max(1, round((sub_bottom - sub_top + 1) * dpr)))
                painter.drawImage(dx, dy, chrome, sx, sy, sw, sh)
                painter.restore()
            else:
                painter.drawImage(
                    sub_left, sub_top, chrome,
                    sub_left - tab_left, sub_top - tab_top,
                    sub_right - sub_left + 1, sub_bottom - sub_top + 1,
                )
            if rect.width() <= 0 or not shown:
                continue
            wave = waves.get(mode)
            waving = wave is not None and wave.wave_running()
            bold = selected or (wave is not None and wave.name_bold())
            layout = lines.get((shown, bold))
            if layout is None:
                layout = self.title_line(shown, bold=bold)
            if waving:
                span = wave.painted_span
                if span is None:
                    span = self.band_cells(wave.wave_frame(), len(shown) + 2 * pad_cells)
                length = len(shown)
                s = min(length, max(0, span[0] - pad_cells))
                e = min(length, max(0, span[1] - pad_cells))
                if s < e:
                    hit = banded.get((id(layout), s, e))
                    drawn = hit[1] if hit is not None and hit[0] is layout else self.baked_band_layout(layout, (s, e))
                else:
                    drawn = layout
            else:
                drawn = layout
            metrics_hit = self._line_metrics.get(id(drawn))
            if metrics_hit is not None and metrics_hit[0] is drawn:
                full_w, line_h = metrics_hit[1], metrics_hit[2]
            else:
                line = drawn.lineAt(0)
                full_w, line_h = line.naturalTextWidth(), line.height()
                if len(self._line_metrics) >= self.BANDED_KEPT:
                    self._line_metrics.clear()
                self._line_metrics[id(drawn)] = (drawn, full_w, line_h)
            top = rect.top() + (rect.height() - line_h) / 2
            ink = self.ink if (waving or selected or hovered) else self.inactive_ink
            image = self.title_image(drawn, ink, dpr, full_w, line_h)
            painter.save()
            painter.setClipRect(rect)
            if full_w > rect.width() + 0.5:
                any_overflow = True
                scroll = scrolls.get(index if mode is None else mode, RESTING_TITLE)
                x = rect.left() - scroll.offset
                # A moving title is its picture moved, not its text laid out again: 1:1 physical
                # pixels via `painter.scale(1 / dpr, 1 / dpr)`, zero `qt_scale_image_32bit`.
                if dpr != 1.0:
                    painter.scale(inv_dpr, inv_dpr)
                    painter.drawImage(round(x * dpr), round(top * dpr), image)
                    second_x = x + full_w + gap
                    if second_x < rect.right():
                        painter.drawImage(round(second_x * dpr), round(top * dpr), image)
                else:
                    painter.drawImage(round(x), round(top), image)
                    second_x = x + full_w + gap
                    if second_x < rect.right():
                        painter.drawImage(round(second_x), round(top), image)
            else:
                if dpr != 1.0:
                    painter.scale(inv_dpr, inv_dpr)
                    painter.drawImage(round(rect.left() * dpr), round(top * dpr), image)
                else:
                    painter.drawImage(rect.left(), round(top), image)
            painter.restore()
            if selected:
                band = self.wipe.active_band(index)
                if band is not None and band.end > band.start:
                    start = max(0.0, band.start)
                    end = min(1.0, band.end)
                    if end > start:
                        x1 = tab_left + round(tab_w * start)
                        x2 = tab_left + round(tab_w * end)
                        if x2 > x1:
                            h = QtTabWipe.UNDERLINE_HEIGHT
                            painter.fillRect(QRect(x1, tab_rect.bottom() - h + 1, x2 - x1, h), self.accent)
        if any_overflow and self.marquee.animation is None:
            self.marquee.follow_overflow(True)

    def title_line(self, shown: str, *, bold: bool) -> QTextLayout:
        """One tab title laid out on a single unwrapped line so naturalTextWidth is exact."""
        kept = self.lines.get((shown, bold))
        if kept is None:
            if len(self.lines) >= self.KEPT:
                self.lines.clear()
            font = QFont(self.font())
            font.setBold(bold)
            kept = self.lines[(shown, bold)] = QTextLayout(shown, font)
            kept.setCacheEnabled(True)
            kept.beginLayout()
            kept.createLine().setLineWidth(1_000_000)
            kept.endLayout()
        return kept

    def title_image(
        self, layout: QTextLayout, ink: QColor, dpr: float,
        full_w: float | None = None, line_h: float | None = None,
    ) -> QImage:
        """One title's line as a 1:1 physical-pixel picture in ``ink`` (a waving one is in its
        band's colours already), LRU-cached so both scrolling and waving titles blit directly."""
        key = (id(layout), ink.rgba(), dpr)
        kept = self._title_images.get(key)
        if kept is not None and kept[0] is layout:
            self._title_images.move_to_end(key)
            return kept[1]
        if full_w is None or line_h is None:
            line = layout.lineAt(0)
            full_w, line_h = line.naturalTextWidth(), line.height()
        image = QImage(max(1, ceil(full_w * dpr)), max(1, ceil(line_h * dpr)),
                       QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        drawing = QPainter(image)
        if dpr != 1.0:
            drawing.scale(dpr, dpr)
        drawing.setPen(ink)
        layout.draw(drawing, QPointF(0, 0))
        drawing.end()
        self._title_images[key] = (layout, image)
        while len(self._title_images) > self.TITLE_IMAGES_KEPT:
            self._title_images.popitem(last=False)
        return image

    def bold_line(self, shown: str, _width: int = 0) -> QTextLayout:
        """A working tab's title, bold, on one line."""
        return self.title_line(shown, bold=True)

    def tabLayoutChange(self) -> None:
        """Qt laid the tabs out again (one grew, closed, was renamed or moved): every remembered
        title place is where its tab was."""
        self._invalidate_tab_geometry()
        self._marquee_dirty = True
        super().tabLayoutChange()

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        self._visible_x = None

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._shown_on_screen = True
        self._visible_x = None
        self._sync_marquee()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        self._shown_on_screen = False
        self._visible_x = None
        super().hideEvent(event)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        self._invalidate_tab_geometry()
        self._tab_chrome.clear()
        super().resizeEvent(event)
        self._sync_marquee()

    def changeEvent(self, event) -> None:  # type: ignore[override]
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            self.lines.clear()  # laid out in the font that just changed
            self._line_metrics.clear()
            self._title_images.clear()
            self._banded.clear()
            self._invalidate_tab_geometry()
            self._tab_chrome.clear()
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self._sync_marquee()
