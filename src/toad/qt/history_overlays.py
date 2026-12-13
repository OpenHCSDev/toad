"""Floating viewport chrome (sticky header, latest jump bar) and reader-position anchors for Qt histories."""

from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from functools import partial

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QUrl
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPen,
    QPixmap,
    QTextDocument,
)
from PySide6.QtWidgets import QPushButton, QWidget
from metaclass_registry.mro_dispatch import handles
from toad.client.fragment_parts import FragmentCollapse
from toad.client.fragments import HistoryFragment
from toad.client.history_changes import HeaderPin, PinnedHeader, TopPage
from toad.client.line_blocks import Divider
from toad.client.reader_position import FragmentLocation, FragmentPosition, RowPosition
from toad.core.projection import MroProjection
from toad.link_opening import OpensLineLinks
from toad.project_link import ExternalProjectLink, ProjectFileLink
from toad.qt.lines import QtLineRenderer
from toad.qt.row_tiles import resolve_backing_format
from toad.qt.tap_highlight import (
    NO_TAP_HIGHLIGHT,
    HeaderTapHighlight,
    PinnedLinkTapHighlight,
)
from toad.qt.virtual_scroll import FragmentRowList, VirtualRowCanvas
from toad.view_actions import LatestJumpBar
from ui_theme.scheme import PrimaryColour, SurfaceHoverColour


class QtLinkPreview(MroProjection[None]):
    """A tapped project link in Qt: an address opens in the system browser; a file has no
    Qt preview view, and the reader is told so."""

    @handles(ExternalProjectLink)
    def address(self, link: ExternalProjectLink, window: OpensLineLinks) -> None:
        QDesktopServices.openUrl(QUrl(link.href))

    @handles(ProjectFileLink)
    def file(self, link: ProjectFileLink, window: OpensLineLinks) -> None:
        window.warn_link(f"{link.href} has no Qt preview view.")


QT_LINK_PREVIEW = QtLinkPreview()


@dataclass(frozen=True)
class QtTopRow(TopPage):
    """No row under a Qt window's top edge: only the scroll offset is known."""

    def reader_position(self, window: VirtualRowCanvas) -> RowPosition:
        return RowPosition(window.scroll_y)

    def row_index(self, model_rows: FragmentRowList) -> int:
        return -1

    @property
    def message(self) -> object:
        """The source identity of the message the pinned header is for; none under an empty top."""
        return None

    def collapse_link(self) -> FragmentCollapse | None:
        return None


@dataclass(frozen=True)
class QtRowUnderTop(QtTopRow):
    """A fragment's row holds the top edge, `into` pixels of its `height` above it. The reader
    is on that message, as Textual's `PageBelowTop` names them, and its fragment decides the
    pinned header."""

    window: VirtualRowCanvas
    fragment: HistoryFragment
    left: int
    width: int
    into: int
    height: int
    row: int

    def row_index(self, model_rows: FragmentRowList) -> int:
        return self.row

    @property
    def message(self) -> object:
        return self.fragment.source_identity

    def collapse_link(self) -> FragmentCollapse | None:
        return self.fragment.header_collapse_link()

    def reader_position(self, window: VirtualRowCanvas) -> FragmentPosition:
        return FragmentPosition(self.fragment.key, self.into / self.height, self.height, block=0)

    def pinned_header(self, window: VirtualRowCanvas) -> PinnedHeader:
        fragment = self.fragment
        dividers = fragment.pinned_dividers
        if not dividers:
            return PinnedHeader((), self.left, self.width)
        threshold = self.window.header_pin_threshold(fragment, self.width)
        if threshold is None or self.into < threshold:
            return PinnedHeader((), self.left, self.width)
        headers = dividers[-1:]
        pinned_h = window.sticky_header.pinned_height(headers, self.width)
        push_y = 0
        if pinned_h > 0:
            fragments = window.model_rows.fragments
            heights = window._heights
            total = min(len(fragments), len(heights))
            source_id = fragment.source_identity
            window._ensure_offsets()
            offsets = window._offsets
            scroll_y = window.verticalScrollBar().value()
            next_row = self.row + 1
            while next_row < total:
                if heights[next_row] > 0:
                    next_top = offsets[next_row] - scroll_y
                    if next_top >= pinned_h:
                        break
                    next_frag = fragments[next_row]
                    if next_frag.has_blocks and next_frag.source_identity != source_id:
                        push_y = next_top - pinned_h
                        if pinned_h + push_y <= 0:
                            return PinnedHeader((), self.left, self.width)
                        break
                next_row += 1
        return PinnedHeader(headers, self.left, self.width, push_y)


@dataclass(frozen=True)
class QtRowLocation(FragmentLocation):
    """A message's row in a Qt window. Qt lays every row out in one step, so a row the model
    holds is laid out; a message with no row is `UnloadedFragment`."""

    row: int
    fragment: HistoryFragment

    def laid_out(self, window: VirtualRowCanvas) -> bool:
        return True

    def destination(self, window: VirtualRowCanvas, fraction: float, captured_height: int = 0) -> float:
        rect = window.row_rect(self.row)
        if captured_height > 0 and not window._reflowed:
            into = round(fraction * captured_height)
            offset = min(into, max(0, rect.height() - 1)) if into >= 0 else into
        else:
            offset = round(fraction * rect.height())
        return window.scroll_y + rect.top() + offset


class QtStickyHeader(HeaderPin, QWidget):
    """`HeaderPin` floated over the history's top edge, drawn by the history rows' own
    delegate. Always `WA_TransparentForMouseEvents` so finger drags starting on the pinned
    header route straight to `QScroller` on the viewport; taps are dispatched from
    `QtHistoryWindow._row_tapped` into `handle_tap` (`@sender`/`#target` links, and `▼`/divider collapse), with live text-color inversion on the tapped span."""

    _MAX_LAID_OUT = 128
    _MAX_PIXMAPS = 48

    def __init__(self, window: VirtualRowCanvas) -> None:
        super().__init__(window)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.history_window = window
        self.documents: tuple[QTextDocument, ...] = ()
        self.drawn: tuple = ()
        self._fast_drawn: tuple = ()
        self._fast_content_drawn: tuple = ()
        self._fast_headers: tuple[Divider, ...] = ()
        self._content_drawn: tuple = ()
        self._full_height: int = 0
        self._push_y: int = 0
        self.laid_out: OrderedDict[tuple[Divider, int], QTextDocument] = OrderedDict()
        self.layout_context: tuple = ()
        self._height_cache: dict[tuple, tuple[tuple[Divider, ...], int]] = {}
        self._backing_format_cache: tuple[int, QImage.Format] | None = None
        self._pixmap_cache: OrderedDict[tuple, QImage] = OrderedDict()
        self.hide()

    def _resolve_documents(
        self, headers: tuple[Divider, ...], width: int
    ) -> tuple[tuple, tuple[QTextDocument, ...] | None]:
        window = self.history_window
        context = (window.rows._font_spec(window.font()), window.rows.links_revision, id(window.rows.renderer))
        if context != self.layout_context:
            self.laid_out.clear()
            self._height_cache.clear()
            self._pixmap_cache.clear()
            self._fast_drawn = ()
            self._fast_content_drawn = ()
            self._fast_headers = ()
            self.layout_context = context
        documents: list[QTextDocument] = []
        for header in headers:
            doc_key = (header, width)
            document = self.laid_out.get(doc_key)
            if document is not None:
                self.laid_out.move_to_end(doc_key)
            else:
                document = window.rows.header_document(header, window.font(), width)
                if document is None:
                    return context, None
                self.laid_out[doc_key] = document
                while len(self.laid_out) > self._MAX_LAID_OUT:
                    self.laid_out.popitem(last=False)
            documents.append(document)
        return context, tuple(documents)

    def pinned_height(self, headers: tuple[Divider, ...], width: int) -> int:
        """Full pixel height of `headers` at `width`, cached by `Divider` object identity
        (retaining strong references while cached) so scroll-frame push-up math skips
        recursive dataclass hashing."""
        window = self.history_window
        cache_key = (
            tuple(id(header) for header in headers),
            width,
            window._font_revision,
            window.rows.links_revision,
            id(window.rows.renderer),
        )
        cached = self._height_cache.get(cache_key)
        if cached is not None:
            return cached[1]
        _context, documents = self._resolve_documents(headers, width)
        if not documents:
            return 0
        total = sum(int(document.size().height()) for document in documents)
        if len(self._height_cache) > self._MAX_LAID_OUT:
            self._height_cache.clear()
        self._height_cache[cache_key] = (headers, total)
        return total

    def draw_pinned(self, headers: tuple[Divider, ...], x: int, width: int, push_y: int = 0) -> None:
        """Every scroll offset pins; only different headers, column, font, link context or
        renderer (a theme) lay anything out again, and recently pinned headers stay cached
        in `laid_out` and `_pixmap_cache` so scrolling and push-up transitions across message
        boundaries run at zero re-layout and zero re-rasterization cost."""
        window = self.history_window
        fast_content_key = (
            tuple(id(header) for header in headers),
            x,
            width,
            window._font_revision,
            window.rows.links_revision,
            id(window.rows.renderer),
        )
        fast_key = (fast_content_key, push_y)
        if fast_key == self._fast_drawn:
            return
        if fast_content_key != self._fast_content_drawn:
            context = (window.rows._font_spec(window.font()), window.rows.links_revision, id(window.rows.renderer))
            content_drawn = (headers, x, width, context)
            drawn = (content_drawn, push_y)
            if drawn == self.drawn:
                self._fast_headers = headers
                self._fast_content_drawn = fast_content_key
                self._fast_drawn = fast_key
                return
            if content_drawn != self._content_drawn:
                _ctx, documents = self._resolve_documents(headers, width)
                if documents is None:
                    return
                self._content_drawn = content_drawn
                self.documents = documents
                self._full_height = sum(int(document.size().height()) for document in documents)
            self._fast_headers = headers
            self._fast_content_drawn = fast_content_key
        else:
            drawn = (self._content_drawn, push_y)
        visible_height = max(0, self._full_height + push_y)
        if visible_height <= 0:
            self.drawn = drawn
            self._fast_drawn = fast_key
            self._push_y = push_y
            self.show_pin(False)
            return
        old_height = self.height() if self.isVisible() else 0
        self.drawn = drawn
        self._fast_drawn = fast_key
        self._push_y = push_y
        if self.width() != width or self.height() != visible_height:
            self.resize(width, visible_height)
            window._floating_covers_cache = None
            if old_height > visible_height:
                window.viewport().update(QRect(x, visible_height, width, old_height - visible_height))
        origin = window.viewport().mapTo(window, QPoint(x, 0))
        if self.pos() != origin:
            self.move(origin)
            window._floating_covers_cache = None
        if not self.isVisible():
            self.raise_()
        self.update()

    def show_pin(self, shown: bool) -> None:
        if not shown:
            self._fast_drawn = ()
        if self.isVisible() != shown:
            self.setVisible(shown)
            self.history_window._floating_covers_cache = None
            if shown:
                self.raise_()

    def handle_tap(self, local: QPoint) -> bool:
        """Handle a tap at `local` (widget coordinates) on the pinned header:
        1. Explicit anchors (`@sender`, `#target`, `▼` disclosure) dispatch their link and
           invert the tapped span text.
        2. Tapping anywhere else on a bus message's pinned header collapses/expands it and
           inverts the pinned header text."""
        y, top = local.y() - self._push_y, 0
        window = self.history_window
        for index, document in enumerate(self.documents):
            doc_h = int(document.size().height())
            if y < top + doc_h:
                tapped = window._tapped_link_in_document(document, local.x(), y - top, self.width(), doc_h)
                collapse = window.top_page().collapse_link()
                if tapped is not None and tapped[0] != collapse:
                    link, href = tapped
                    window._set_tap_highlight(PinnedLinkTapHighlight(index, href))
                    window.dispatch_sync(link)
                    return True
                if collapse is not None:
                    window._set_tap_highlight(HeaderTapHighlight(window.top_page().message))
                    window.toggle_fragment(collapse)
                    return True
                return False
            top += doc_h
        return False

    def paintEvent(self, event) -> None:  # type: ignore[override]
        if not self.documents or self._full_height <= 0:
            return
        painter = QPainter(self)
        bg_hex, bg_color, fg_color = self.history_window.rows._theme_colours()
        highlight = self.history_window.tap_highlight
        top_page = self.history_window.top_page() if highlight.may_pin() else None
        if top_page is not None and any(
                highlight.on_pinned(index, top_page) for index in range(len(self.documents))):
            painter.fillRect(self.rect(), bg_color)
            if self._push_y:
                painter.translate(0, self._push_y)
            palette = self.palette()
            for index, document in enumerate(self.documents):
                active = highlight if highlight.on_pinned(index, top_page) else NO_TAP_HIGHLIGHT
                active.paint_document(painter, document, palette, bg_color, fg_color)
                painter.translate(0, document.size().height())
            painter.end()
            self.history_window.tap_highlight_painted()
            return
        dpr = self.devicePixelRatioF()
        dev_id = id(painter.device())
        cached_fmt = self._backing_format_cache
        if cached_fmt is not None and cached_fmt[0] == dev_id:
            img_format = cached_fmt[1]
        else:
            img_format = resolve_backing_format(self, painter)
            self._backing_format_cache = (dev_id, img_format)
        key = (self._content_drawn, self.width(), self._full_height, dpr, bg_hex, img_format)
        image = self._pixmap_cache.get(key)
        if image is not None:
            self._pixmap_cache.move_to_end(key)
        else:
            image = QImage(max(1, round(self.width() * dpr)), max(1, round(self._full_height * dpr)), img_format)
            image.fill(bg_color)
            drawing = QPainter(image)
            if dpr != 1.0:
                drawing.scale(dpr, dpr)
            context = QAbstractTextDocumentLayout.PaintContext()
            context.palette = self.palette()
            for document in self.documents:
                document.documentLayout().draw(drawing, context)
                drawing.translate(0, document.size().height())
            drawing.end()
            self._pixmap_cache[key] = image
            while len(self._pixmap_cache) > self._MAX_PIXMAPS:
                self._pixmap_cache.popitem(last=False)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        if dpr != 1.0:
            painter.scale(1.0 / dpr, 1.0 / dpr)
            painter.drawImage(0, round(self._push_y * dpr), image)
        else:
            painter.drawImage(0, self._push_y, image)
        painter.end()


class QtJumpBar(LatestJumpBar, QPushButton):
    """The shared `LatestJumpBar` as a floating button over the history's viewport; clicking
    it jumps the window back to the latest row. Text and border take PrimaryColour, as
    Textual's `BackToBottom` takes `PrimaryText`.

    Renders its rounded pill once into a device-ratio `QPixmap` so scroll frames that
    repaint the viewport strip underneath blit a cached pixmap instead of re-evaluating
    a stylesheet `QPushButton` every frame."""

    def __init__(self, parent: QWidget, renderer: QtLineRenderer) -> None:
        super().__init__(self.label, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._bg_color = QColor()
        self._primary_color = QColor()
        self._pill_cache: tuple[tuple, QPixmap] | None = None
        self._size_hint_cache: dict[tuple[str, str], QSize] = {}
        font = QFont(self.font())
        font.setBold(True)
        self.setFont(font)
        renderer.themed(self, partial(self.paint_colours, renderer))
        self.hide()

    def paint_colours(self, renderer: QtLineRenderer) -> None:
        scheme = renderer.scheme
        self._primary_color = QColor(PrimaryColour.rgb(scheme).hex)
        self._bg_color = QColor(SurfaceHoverColour.rgb(scheme).hex)
        self._pill_cache = None
        if self.isVisible():
            self.update()

    def sizeHint(self) -> QSize:  # type: ignore[override]
        font = self.font()
        text = self.text()
        key = (font.key(), text)
        try:
            return self._size_hint_cache[key]
        except KeyError:
            metrics = QFontMetrics(font)
            text_size = metrics.size(0, text)
            size = QSize(text_size.width() + 24, text_size.height() + 10)
            self._size_hint_cache.clear()
            self._size_hint_cache[key] = size
            return size

    def paintEvent(self, event) -> None:  # type: ignore[override]
        dpr = self.devicePixelRatioF()
        width, height = self.width(), self.height()
        if width <= 0 or height <= 0:
            return
        down = self.isDown()
        key = (width, height, dpr, down, self.text(), self._bg_color.rgb(), self._primary_color.rgb())
        cached = self._pill_cache
        if cached is not None and cached[0] == key:
            pixmap = cached[1]
        else:
            pixmap = QPixmap(max(1, round(width * dpr)), max(1, round(height * dpr)))
            pixmap.setDevicePixelRatio(dpr)
            pixmap.fill(Qt.GlobalColor.transparent)
            drawing = QPainter(pixmap)
            drawing.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            bg = self._bg_color.darker(115) if down else self._bg_color
            drawing.setBrush(bg)
            drawing.setPen(QPen(self._primary_color, 1.0))
            box = QRectF(0.5, 0.5, width - 1.0, height - 1.0)
            radius = min(14.0, height / 2.0)
            drawing.drawRoundedRect(box, radius, radius)
            drawing.setFont(self.font())
            drawing.setPen(self._primary_color)
            drawing.drawText(QRect(0, 0, width, height), Qt.AlignmentFlag.AlignCenter, self.text())
            drawing.end()
            self._pill_cache = (key, pixmap)
        painter = QPainter(self)
        painter.drawPixmap(0, 0, pixmap)
        painter.end()

    @property
    def jump_shown(self) -> bool:
        return self.isVisible()

    def show_jump(self, shown: bool) -> None:
        self.setVisible(shown)
