"""A conversation's history as Qt draws it.

The shared pager (toad.client.history_pager) reads, keeps and evicts the pages and
follows the end; the shared ReadMarkedHistory marks read what the reader was shown.
Qt draws the loaded pages as pyqt-reactive virtual rows: one row per shown fragment,
its line blocks rendered as rich text on the delegate's thread pool while the row
paints plain, and only the rows on screen laid out. Heights are pixels, so the pager's
rows are pixels here.
"""

from __future__ import annotations


import asyncio
from bisect import bisect_right
from collections import OrderedDict
from dataclasses import dataclass

import shiboken6
from collections.abc import Awaitable, Callable, Iterator
from contextlib import asynccontextmanager
from functools import partial
from math import ceil, copysign
from pathlib import Path
from time import monotonic
from typing import ClassVar
from weakref import WeakSet

from PySide6.QtCore import (
    QEvent,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPalette,
    QPen,
    QPixmap,
    QScrollEvent,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QPushButton,
    QScroller,
    QScrollerProperties,
    QWidget,
)
from agent_comms.messaging.surface_provider import CommsSurfaceProvider
from agent_comms.team.team_hud import TeamBoardCut
from agent_comms.ui_model.surface_providers.run_output import RunOutputProvider
from agent_comms.ui_model.surface_providers.team_board import TeamBoardProvider
from agent_comms.ui_model.team_board_surface import TeamBoardCutSurface
from metaclass_registry.mro_dispatch import handles
from rich.style import Style
from toad.client.fragment_parts import FragmentCollapse, Shown
from toad.client.message_surfaces import (
    MessageRunOutputReader,
    MessageSurfaceReader,
    MessageTeamBoardReader,
)
from toad.client.paging_window import (
    PagingWindow,
)
from toad.client.presentation_budget import PresentationBudget
from toad.client.reader_travel import (
    DirectionalPreparation,
    OffScreenRunway,
    Runway,
)
from toad.core.projection import MroProjection
from toad.qt.core_events import QtCoreObserver
from toad.qt.history_adapter import QtConversationHistory, QtPage
from toad.qt.history_delegate import HistoryRowDelegate
from toad.qt.surface_document import QtSurfaceDocument, QtSurfaceObject
from toad.qt.row_tiles import (
    RowPictures,
    resolve_backing_format,
    widget_backing_format,
)
from toad.qt.tap_highlight import (
    NO_TAP_HIGHLIGHT,
    HeaderTapHighlight,
    PinnedLinkTapHighlight,
    RowLinkTapHighlight,
    TapHighlight,
)
from toad.qt.virtual_scroll import FragmentRowList, VirtualRowCanvas
from toad.arrivals import PagedArrivalReader
from toad.client.view_settings import SettingsReading, ViewSettingsOwner
from toad.client.view_layout import SurfaceViewFollower
from toad.qt.finger_press import FingerPress, Press
from toad.client.fragments import HistoryFragment
from toad.link_opening import OpensLineLinks, TogglesFragmentShown
from toad.navigation_target import NavigationTarget
from toad.project_link import ExternalProjectLink, ProjectFileLink, ProjectLink
from toad.client.line_blocks import Divider, LineLink
from toad.client.history_changes import (
    HeaderPin,
    PinnedHeader,
    PinsMessageHeader,
    TopPage,
)
from toad.client.reader_position import (
    FragmentLocation,
    FragmentPosition,
    ReaderPosition,
    RowPosition,
    TailPosition,
    UnloadedFragment,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from toad.message_rows import Speaker
from toad.qt.live_turn import LiveTurnHistoryHost, QtLiveBlock
from toad.qt.workspace_frame import QtWorkspaceHosted
from toad.markdown_links import LinkContext
from toad.qt.hints import QtCallbackHintTarget, QtHintTargetSource
from toad.qt.lines import QtLineRenderer
from toad.reader_actions import ReaderAction
from toad.view_actions import LatestJumpBar, ShowsLatestJumpBar
from toad.heap import HEAP
from toad.qt.qt_types import paint_rounded_rect, single_shot_timer
from ui_theme.scheme import BackgroundColour, PrimaryColour, SurfaceHoverColour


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
            bg = self._bg_color.darker(115) if down else self._bg_color
            box = QRectF(0.5, 0.5, width - 1.0, height - 1.0)
            radius = min(14.0, height / 2.0)
            paint_rounded_rect(drawing, box, radius, bg, QPen(self._primary_color, 1.0))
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


class QtInlineSurfaceObject(MessageSurfaceReader, QtSurfaceObject):
    """A scoped reader rendered by the native document."""


class QtTeamBoardObject(MessageTeamBoardReader, QtCoreObserver, QtInlineSurfaceObject):
    """Follow the selected board through Qt's native event delivery."""


class QtRunOutputObject(MessageRunOutputReader, QtInlineSurfaceObject):
    """Render the shared output reader in the native document."""


class QtMessageDocument(QtSurfaceDocument, MroProjection[QtSurfaceObject]):
    """The history's document opens typed providers through its actual client."""

    def __init__(self, scope: ViewSettingsOwner, renderer: QtLineRenderer) -> None:
        super().__init__()
        self.scope = scope
        self.renderer = renderer

    def append_provider(self, provider: CommsSurfaceProvider) -> QtSurfaceObject:
        return self.project_value(provider)

    @property
    def surface_width(self) -> int:
        metrics = self.font_metrics()
        return max(1, int((self.textWidth() - 2 * self.documentMargin()) /
                          max(1, metrics.horizontalAdvance("0"))))

    @property
    def surface_padding(self) -> Style:
        return Style(bgcolor=BackgroundColour.rgb(self.renderer.scheme).hex)

    @handles(RunOutputProvider)
    def run_output(self, provider: RunOutputProvider) -> QtSurfaceObject:
        surface = provider.open(
            self.scope.app.project_dir, width=self.surface_width, padding_style=self.surface_padding,
        )
        return self.append_surface(
            surface, self.renderer,
            reader_factory=partial(QtRunOutputObject, scope=self.scope, provider=provider),
        )

    @handles(TeamBoardProvider)
    def team_board(self, provider: TeamBoardProvider) -> QtSurfaceObject:
        surface = TeamBoardCutSurface(
            TeamBoardCut(), width=self.surface_width, padding_style=self.surface_padding,
        )
        return self.append_rich_surface(
            surface, self.renderer,
            reader_factory=partial(QtTeamBoardObject, scope=self.scope, provider=provider),
        )


class QtHistoryWindow(
    PagedArrivalReader,
    ShowsLatestJumpBar,
    QtWorkspaceHosted,
    VirtualRowCanvas,
    PagingWindow,
    TogglesFragmentShown,
    PinsMessageHeader,
    SettingsReading,
    SurfaceViewFollower,
    QtHintTargetSource,
    LiveTurnHistoryHost,
    metaclass=PyQtWidgetMeta,
):
    """The reader window of one Qt conversation: prefix-sum virtual rows of the history's
    shown fragments, scrolled by pixel without `QListView`/`QAbstractListModel` overhead. It
    answers the shared pager's window contract: reaching the top reads older pages, the bottom
    newer ones, End and the reader at the end follow the newest row, and rows that arrive or
    are evicted above the reader leave the row they are reading where it was."""

    @property
    def _hidden_or_gone(self) -> bool:
        return self.widget_gone or not self.isVisible()

    def _visible_row_hints(self, host, make_callback: Callable[[int, HistoryFragment, QPoint], Callable[[], None]]):
        if self._hidden_or_gone:
            return ()
        vp = self.viewport()
        vp_rect = vp.rect()
        targets = []
        for fragment in self.visible_fragments():
            row = self.model_rows.row_of(fragment.key)
            if row < 0:
                continue
            rect = self.row_rect(row)
            if rect.isEmpty() or not rect.intersects(vp_rect):
                continue
            pt = QPoint(max(4, rect.left() + 4), max(2, rect.top() + 2))
            x, y = self.hint_anchor(vp, host, pt)
            targets.append(QtCallbackHintTarget(vp, x, y, make_callback(row, fragment, pt)))
        return targets

    def primary_hint_targets(self, host):
        return self._visible_row_hints(
            host, lambda row, fragment, _pt: partial(self._activate_header_hint, row, fragment),
        )

    def _activate_header_hint(self, row: int, fragment: HistoryFragment) -> None:
        self.setFocus(Qt.FocusReason.ShortcutFocusReason)
        if not self.widget_gone and 0 <= row < self.model_rows.rowCount():
            self.toggle_fragment(fragment)

    def context_hint_targets(self, host):
        return self._visible_row_hints(
            host, lambda _row, _fragment, pt: partial(self._emit_block_menu_at, pt),
        )

    block_menu_requested = Signal(object, QPoint, name="blockMenuRequested")

    history: QtConversationHistory
    rows: HistoryRowDelegate
    sticky_header: QtStickyHeader
    jump_bar: QtJumpBar
    _cached_font_line_spacing: tuple[QFont, int] | None = None
    _font_revision: int = 0
    _last_paint_at: float = 0.0
    _floating_covers_cache: tuple[list[QRect], list[QRect]] | None = None
    arrival_slide_distance: float = 36.0
    # `scroll_revision`, `history_change` and `keep_reader` are JumpsToLatest's (shared with Textual).

    @property
    def is_attached(self) -> bool:
        """Whether the window is still in its view, as Textual's `Widget.is_attached`
        answers for `HistoryWindow`: `BoundView` publishes only into an attached window."""
        return not self.widget_gone and self.parent() is not None

    @property
    def widget_gone(self) -> bool:
        """Whether Qt has destroyed this window's widget. Every Qt read of a destroyed widget
        raises RuntimeError; a late task that may outlive the view asks this first, and no
        code here catches that RuntimeError: caught, it hid every other one under it."""
        return not shiboken6.isValid(self)

    def __init__(self, renderer: QtLineRenderer, pictures: RowPictures, scope,
                 parent: QWidget | None = None) -> None:
        super().__init__(HistoryRowDelegate(renderer, pictures, scope.app.render_processes), parent)
        self._last_viewport_width: int = 0
        self._viewport_resize_pending: bool = False
        self._vbar = self.verticalScrollBar()
        self._viewport = self.viewport()
        self._overlay_scrollbar = None
        self._top_page_cache: tuple[tuple[int, int, int], QtTopRow] | None = None
        self._visible_cache: tuple[tuple[int, int, int], tuple[HistoryFragment, ...]] | None = None
        self._last_scroll_at: float = 0.0
        self.actively_scrolling = False
        self._tree_change_depth: int = 0
        self._scroll_idle_callbacks: list[Callable[[], None]] = []
        self.tap_highlight: TapHighlight = NO_TAP_HIGHLIGHT
        # Mark the history window opaque with the theme's background colour so repainting
        # floating overlays (`QtJumpBar`, `QtStickyHeader`) or the viewport stops here instead
        # of walking up 5 ancestor widgets to the app on every scroll frame.
        self.setAutoFillBackground(True)
        self._apply_opaque_background()
        self.configuration_scope = scope  # the view this window reads in
        # Rows draw by the app's renderer: a new scheme or diff marks draws them again.
        renderer.follows_theme(self, self.restyle_rows)
        self.draft: tuple[HistoryFragment, ...] = ()  # after the pages, as Textual's `CliDraft`
        self.live_blocks: list[QtLiveBlock] = []  # after the draft, as Textual's live blocks
        self.histories: WeakSet = WeakSet()
        self._history_lock = asyncio.Lock()
        self.presentation_budget = PresentationBudget(
            buffer_viewports=scope.app.saved_settings.current.ui.history_buffer_viewports,
        )
        self.lookahead = DirectionalPreparation(self)
        self.reader_position = TailPosition()
        self._anchored = True
        self._restoring = False
        self._preparing = False
        self._prepare_timer = single_shot_timer(self.prepare_viewport, parent=self)
        self._settle_timer = single_shot_timer(self._on_settle_timer, parent=self)
        self._viewport_resize_timer = single_shot_timer(self._apply_viewport_width_change, parent=self)
        self._tap_highlight_timer = single_shot_timer(self._clear_tap_highlight, self.tap_highlight.tap_flash_duration_ms, self)
        self._tile_prewarm_timer = single_shot_timer(self._prewarm_tile_slice, 16, self)
        self.verticalScrollBar().valueChanged.connect(self.scrolled)
        self._scroll_frame_timer = QTimer(self)
        self._scroll_frame_timer.setTimerType(Qt.TimerType.CoarseTimer)
        self._scroll_frame_timer.setSingleShot(True)
        self._scroll_frame_timer.timeout.connect(self._scroll_frame)
        self._scroll_frame_pending = False
        self._overshoot = 0.0
        _scroller = QScroller.scroller(self.viewport())
        _scroller.stateChanged.connect(self._on_scroller_state)
        self.jump_bar = QtJumpBar(self, renderer)
        self.jump_bar.clicked.connect(self.jump_to_latest)
        self.sticky_header = QtStickyHeader(self)
        self.destroyed.connect(self._on_widget_destroyed)
        self._fling_stopped = False
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(self._emit_block_menu_at)
        FingerPress.install(QApplication.instance()).tapped.connect(self._row_tapped)
        self._reader_shortcuts = scope.app.action_keys.bind_family(self, ReaderAction, self)

    def surface_document(self, renderer: QtLineRenderer) -> QtMessageDocument:
        return QtMessageDocument(self.configuration_scope, renderer)

    def apply_surface_preferences(self) -> None:
        self.rows.refresh_surfaces()

    @property
    def animation_clock(self):
        return self.configuration_scope.app.animation_clock

    @property
    def arrival_animation_visible(self) -> bool:
        return not self.widget_gone and self.isVisible()

    def arrival_rows_height(self, keys: tuple[object, ...]) -> float | None:
        if self.widget_gone:
            return None
        model_rows = self.model_rows
        rows = [row for key in keys if (row := model_rows.row_of(key)) >= 0]
        if not rows:
            return None
        self.execute_layout()
        return float(sum(self.row_rect(row).height() for row in rows))

    def prepare_arrival_layout(self) -> None:
        if not self.widget_gone:
            self.execute_layout()

    def repaint_arrival_keys(self, keys: tuple[object, ...]) -> None:
        """Only the rising rows (plus any local upward slide band): a whole-viewport update
        every tick flickers the pinned header."""
        if self.widget_gone:
            return
        model_rows = self.model_rows
        extra = ceil(self.arrival_slide_distance)
        for key in keys:
            if (row := model_rows.row_of(key)) >= 0:
                self.update_row(row, extra_bottom=extra)

    def _on_widget_destroyed(self, *_args) -> None:
        self.stop_arrival_motion()

    async def acquire_links(self, app) -> None:
        """The names this conversation's bodies link through; redraw rows only if links changed."""
        links = await LinkContext.observed(app.renderer.links.root, app.coordination_access)
        changed = self.rows.link(links)
        app.renderer.links = links
        if changed:
            self.show_pages()

    def _scroll_by_page(self, direction: int) -> None:
        bar = self.verticalScrollBar()
        target = bar.value() + direction * self.viewport().height()
        bar.setValue(min(bar.maximum(), max(bar.minimum(), target)))

    def action_page_down(self) -> None:
        """Move the reader one page toward the latest message (Textual's `ReaderAction`
        family calls the Textual-named `action_page_down` on the window; Qt exposes the
        same method here and drives the scroll bar by one viewport."""
        self._scroll_by_page(1)

    def action_page_up(self) -> None:
        """One viewport-height's scroll toward older history, the Qt mirror of
        Textual's `PageUpAction`."""
        self._scroll_by_page(-1)

    def _after_jump_bar_change(self, shown: bool) -> None:
        self._floating_covers_cache = None
        if shown:
            self._place_jump_bar()
            QTimer.singleShot(0, self, self._reposition_jump_bar)

    def _reposition_jump_bar(self) -> None:
        if not self.widget_gone and self.jump_bar.isVisible():
            self._place_jump_bar()

    def _place_jump_bar(self) -> None:
        """Position the floating bar over the viewport's bottom-center. The bar is a child
        of the window, not the viewport, so coordinates map through `viewport().mapTo(self)`
        — that way QScroller's gesture grab on the viewport can't swallow a tap on the bar."""
        vp = self.viewport()
        hint = self.jump_bar.sizeHint()
        self.jump_bar.resize(hint)
        point_in_vp = QPoint((vp.width() - hint.width()) // 2, vp.height() - hint.height() - 12)
        self.jump_bar.move(vp.mapTo(self, point_in_vp))
        self.jump_bar.raise_()
        self._floating_covers_cache = None

    def _apply_viewport_width_change(self) -> None:
        """Re-measure rows once after a viewport-only width change (e.g. `setViewportMargins`
        from `OverlayScrollBar.follow`). Deferred off `viewportEvent` so Qt's own scrollbar
        geometry updates inside `doItemsLayout` can never recurse back into `rows_changed`.
        Hidden tabs defer width re-layout until `showEvent` so toggling a sidebar with 25
        open tabs only re-lays out the single visible tab."""
        if self.widget_gone:
            self._viewport_resize_pending = False
            return
        if not self.isVisible():
            self._viewport_resize_pending = True
            return
        self._viewport_resize_pending = False
        width = self._viewport.width()
        if width > 0 and width != self._last_viewport_width:
            self._last_viewport_width = width
            if self._layout_width_measured != width:
                self._layout_width_measured = 0
                self.rows.width_changed()
                self.rows_changed(force_repaint=True)

    def _floating_cover_widgets(self):
        return (self.sticky_header, self.jump_bar)

    def floating_covers(self) -> tuple[list[QRect], list[QRect]]:
        """Only this window's two floating overlays (`sticky_header` and `jump_bar`),
        cached across steady scroll ticks and invalidated whenever either overlay or the
        viewport moves, resizes, or toggles visibility."""
        cached = self._floating_covers_cache
        if cached is not None:
            return cached
        result = self._compute_floating_covers()
        self._floating_covers_cache = result
        return result

    def _invalidate_tap_highlight(self, highlight: TapHighlight) -> None:
        if not self.widget_gone:
            highlight.invalidate_in(self)

    def _set_tap_highlight(self, highlight: TapHighlight) -> None:
        previous = self.tap_highlight
        self.tap_highlight = highlight
        self._invalidate_tap_highlight(previous)
        self._invalidate_tap_highlight(highlight)
        self._tap_highlight_timer.stop()
        self._tap_highlight_seen = False

    _tap_highlight_seen = False
    """Whether the highlight has been painted yet: it is shown for its whole time from then, however
    long what the tap started held the first paint."""

    def tap_highlight_painted(self) -> None:
        if not self._tap_highlight_seen:
            self._tap_highlight_seen = True
            self._tap_highlight_timer.start()

    def _clear_tap_highlight(self) -> None:
        previous = self.tap_highlight
        if previous is NO_TAP_HIGHLIGHT:
            return
        self.tap_highlight = NO_TAP_HIGHLIGHT
        self._tap_highlight_timer.stop()
        self._invalidate_tap_highlight(previous)

    def _row_tapped(self, press: Press) -> None:
        """A tap on a row or pinned sticky header: a tapped link opens and inverts its text;
        tapping a bus message's header divider collapses/expands it and inverts the header
        text; otherwise a message whose head is above the viewport glides its head to the top.
        A tap while rows are still flinging only stops the fling."""
        viewport = self.viewport()
        if not press.within(viewport):
            return
        stopped, self._fling_stopped = self._fling_stopped, False
        scroller = QScroller.scroller(viewport)
        if stopped or scroller.state() == QScroller.State.Scrolling:
            scroller.stop()
            press.claim()
            return
        point_in_window = press.at(self)
        if self.sticky_header.isVisible() and self.sticky_header.geometry().contains(point_in_window):
            if self.sticky_header.handle_tap(point_in_window - self.sticky_header.pos()):
                press.claim()
                return
        point = press.at(viewport)
        row = self.row_at_point(point)
        if row < 0:
            return
        fragment = self.model_rows.fragments[row]
        tapped = self._tapped_link_at(row, point)
        if tapped is not None and tapped[0] != fragment.in_flow_collapse_link():
            link, href = tapped
            self._set_tap_highlight(RowLinkTapHighlight(fragment.key, href))
            press.claim()
            self.dispatch_sync(link)
        elif (collapse := tapped[0] if tapped is not None else self._header_collapse_at(row, point)) is not None:
            self._set_tap_highlight(HeaderTapHighlight(fragment.source_identity))
            press.claim()
            self.toggle_fragment(collapse)
        elif self.reveal_head_at(point):
            press.claim()

    def _header_collapse_at(self, row: int, point: QPoint) -> FragmentCollapse | None:
        """If `point` (viewport coordinates) landed on a bus message's header divider lines
        or timestamp (outside an explicit `@sender`/`#target` anchor), return its collapse link."""
        fragment = self.model_rows.fragments[row]
        collapse = fragment.in_flow_collapse_link()
        if collapse is None:
            return None
        rect = self.row_rect(row)
        y_in_row = point.y() - rect.top()
        width = self.rows.layout_width(rect.width())
        block_index, _line = self.rows.block_row(fragment, self.font(), width, y_in_row)
        blocks = fragment.line_blocks
        return blocks[block_index].header_collapse_link(collapse) if block_index < len(blocks) else None

    _TOUCH_LINK_OFFSETS: ClassVar[tuple[tuple[int, int], ...]] = (
        (0, -4), (0, 4), (0, -8), (0, 8), (-3, 0), (3, 0),
    )
    """Touch-slop offsets probed around a tap so a finger near a 16 px sender/receiver name
    in a header opens that conversation tab instead of falling through to header collapse."""

    def _tapped_link_in_document(
        self, document: QTextDocument, local_x: int, local_y: int, width: int, height: int
    ) -> tuple[LineLink, str] | None:
        """The `(link, href)` at `(local_x, local_y)` in `document`, preferring higher
        `touch_priority` links (`@sender`/`#target`, URLs, files) within touch slop."""
        layout = document.documentLayout()
        href = layout.anchorAt(QPointF(local_x, local_y))
        exact = (LineLink.from_href(href), href) if href else None
        if exact is not None and exact[0].touch_priority > 0:
            return exact
        for dx, dy in self._TOUCH_LINK_OFFSETS:
            probe_x, probe_y = local_x + dx, local_y + dy
            if 0 <= probe_x < width and 0 <= probe_y < height:
                nearby_href = layout.anchorAt(QPointF(probe_x, probe_y))
                if nearby_href:
                    nearby = LineLink.from_href(nearby_href)
                    if nearby.touch_priority > 0:
                        return nearby, nearby_href
        return exact

    def _document_at_row(self, row: int, point: QPoint):
        rect = self.row_rect(row)
        width = self.rows.layout_width(rect.width())
        document = self.rows.row_document_for(self.model_rows.fragments[row], self.font(), width)
        return document, point - rect.topLeft(), rect

    def _tapped_link_at(self, row: int, point: QPoint) -> tuple[LineLink, str] | None:
        """The `(link, href)` under `point` in `row`."""
        if self.row_rect(row).isEmpty():
            return None
        document, local, rect = self._document_at_row(row, point)
        return self._tapped_link_in_document(document, local.x(), local.y(), rect.width(), rect.height())

    def surface_at(self, point: QPoint) -> QtSurfaceObject | None:
        row = self.row_at_point(point)
        if row < 0:
            return None
        document, local, _rect = self._document_at_row(row, point)
        return document.surface_at(QPointF(local))

    def anchor_at(self, point: QPoint) -> str:
        """The href of the link drawn at `point` (viewport coordinates), or "" over plain text."""
        row = self.row_at_point(point)
        if row < 0:
            return ""
        document, local, _rect = self._document_at_row(row, point)
        return document.documentLayout().anchorAt(QPointF(local))

    # The shared link handlers (`OpensLineLinks`) open through this app and warn on this view.

    @property
    def app(self):
        return self.history.app

    def select_target(self, target: NavigationTarget) -> None:
        self.app.open_target(target)

    def select_historical(self, name: str, source: str) -> None:
        self.warn_link(f"@{name}'s recorded identity in {source} has no Qt view.")

    def preview_link(self, link: ProjectLink) -> None:
        QT_LINK_PREVIEW.project_value(link, self)

    def warn_link(self, text: str) -> None:
        self.history.view.flash_error(text)

    def run_link(self, work: Callable[[], Awaitable[None]]) -> None:
        self.history.run_worker(work)

    def show_file(self, path: Path) -> None:
        """A kept file opens in the application the system names for it."""
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(path))):
            self.warn_link(f"No application opens {path.name}; it is kept at {path}.")

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        """Follow the application-wide text scale (`QApplication.setFont`) automatically."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and not self.widget_gone:
            self._cached_font_line_spacing = None
            self._font_revision += 1
            self._layout_font_key = ""
            self.rows.width_changed()
            self.rows_changed(force_repaint=True)
            self.repin_header()

    def toggleable_fragments(self) -> tuple[HistoryFragment, ...]:
        """The drawn rows and the loaded ones beside them: a long message's parts outside the
        drawn range collapse and expand with the rest of it."""
        return tuple({fragment.key: fragment for fragment in (
            *self.history.fragments, *self.model_rows.fragments)}.values())

    def apply_fragment_shown(
        self, target: HistoryFragment, changes: list[tuple[HistoryFragment, Shown]]
    ) -> None:
        """A message toggled from below its head (the pinned header of a long one) puts its head on
        the top edge: collapsed, its head is all it draws, and where that lay outside the drawn
        range the window drew nothing at all."""
        head = target.message_head(self.toggleable_fragments())
        show = partial(self._show_toggled, head, changes)
        if self.message_top(head.key) is None and any(shown.collapsed for _, shown in changes):
            self.run_link(partial(self.history.show_from_head, head, show))
        else:
            show()

    def _show_toggled(self, head: HistoryFragment, changes: list[tuple[HistoryFragment, Shown]]) -> None:
        top = self.message_top(head.key)
        if top is None or top < self.scroll_y:
            self.release_anchor()
            self._flush_reader_scroll()
            self.reader_position = FragmentPosition(head.key, 0.0, 1, block=0)
        self.history.apply_shown(changes)
        self.request_preparation()

    def _emit_block_menu_at(self, point: QPoint) -> None:
        """Right-click or long-press at ``point`` (viewport coordinates): emit the
        fragment under that row so ConversationView can open the block menu."""
        row = self.row_at_point(point)
        if row < 0:
            return
        fragment = self.model_rows.fragments[row]
        self.block_menu_requested.emit(fragment, self.viewport().mapTo(self.window(), point))

    # Geometry, in pixels

    @property
    def scroll_y(self) -> float:
        return 0.0 if self.widget_gone else self._vbar.value()

    @scroll_y.setter
    def scroll_y(self, value: float) -> None:
        if not self.widget_gone:
            self._vbar.setValue(int(value))

    @property
    def scroll_target_y(self) -> float:
        """Where the rows are being carried (`animated_travel`), within what is loaded; where
        they are when nothing carries them."""
        return max(0.0, min(self.max_scroll_y, self.scroll_y + self.animated_travel))

    @property
    def max_scroll_y(self) -> float:
        return 0.0 if self.widget_gone else self._vbar.maximum()

    @property
    def tail_scroll_y(self) -> float:
        return self.max_scroll_y

    def _viewport_height_safe(self) -> int:
        return 0 if self.widget_gone else self._viewport.height()

    @property
    def viewport_rows(self) -> int:
        return self._viewport_height_safe()

    @property
    def content_rows(self) -> int:
        return self._viewport_height_safe()

    @property
    def unfilled_rows(self) -> int:
        height = self._viewport_height_safe()
        if height == 0:
            return 0
        if self._vbar.maximum() > 0:
            return 0
        return max(0, height - self.total_height())

    def toolkit_animated_travel(self) -> float:
        """Pixels a fling's momentum (`fling_travel`) still carries the rows."""
        return 0.0 if self.widget_gone else self.fling_travel()

    def fling_travel(self) -> float:
        """How far a fling's speed carries the rows at QScroller's deceleration (v²/2a, the
        distance QScroller itself plans), whether or not rows are loaded that far: Qt stops
        a fling at the loaded edge, and the rows it was thrown towards are what the reader
        asked for."""
        scroller = QScroller.scroller(self._viewport)
        if scroller.state() != QScroller.State.Scrolling:
            return 0.0
        speed = scroller.velocity().y()
        deceleration = scroller.scrollerProperties().scrollMetric(
            QScrollerProperties.ScrollMetric.DecelerationFactor)
        return copysign(speed * speed / (2 * deceleration) * scroller.pixelPerMeter().y(), speed)

    @property
    def presenting(self) -> bool:
        return False if self.widget_gone else self.isVisible()

    def runway(self, history) -> OffScreenRunway:
        if not self.presenting:
            return OffScreenRunway()
        return Runway(int(self.scroll_y), int(self.max_scroll_y - self.scroll_y))

    @property
    def has_viewport_width(self) -> bool:
        return not self.widget_gone and self.viewport_width() > 0

    def unprepared_row(self, fragment: HistoryFragment) -> tuple[object, ...]:
        if self.widget_gone:
            return ()
        font, width = self.font(), self.viewport_width()
        rows = self.rows
        key = rows.fragment_key(fragment, font, width)
        return () if rows.is_prepared(key) or rows.ensure_inline_prepared(fragment, font, width, key=key) else (
            (key, rows.row_preparation(fragment, font, width)),
        )

    def header_pin_threshold(self, fragment: HistoryFragment, width: int) -> float | None:
        if self.widget_gone:
            return None
        return self.rows.header_pin_threshold(fragment, self.font(), width)

    def prepare_changed_fragments(self, changed: tuple[HistoryFragment, ...]) -> bool:
        """Prepare newly toggled/changed fragments at this window's font and width; returns
        whether any fragment needs a layout pass."""
        if self.widget_gone:
            return False
        font, width = self.font(), self.viewport_width()
        rows = self.rows
        needs_layout = False
        for fragment in changed:
            if not fragment.has_blocks:
                needs_layout = True
            elif width > 0:
                key = rows.fragment_key(fragment, font, width)
                if rows.is_prepared(key) or rows.ensure_inline_prepared(fragment, font, width, key=key):
                    needs_layout = True
                else:
                    # Off screen no paint asks for the new look, which would then show
                    # only once the row had been scrolled to.
                    rows.styled_formatting(key, fragment, font, width)
        return needs_layout

    def apply_status_updates(self, updates: list[tuple[HistoryFragment, Shown]]) -> None:
        """Apply height-preserving notification status updates without wiping row heights,
        re-running layout, or forcing a full-viewport repaint."""
        if self.widget_gone or not updates:
            return
        font, width = self.font(), self.viewport_width()
        model_rows = self.model_rows
        rows = self.rows
        unprepared: list[HistoryFragment] = []
        for fragment, previous_shown in updates:
            row = model_rows.row_of(fragment.key)
            if width > 0 and rows.prepare_status_update(fragment, previous_shown, font, width, row):
                if row >= 0 and self.row_is_visible(row):
                    self.update_row(row)
            else:
                unprepared.append(fragment)
        if unprepared:
            self.prepare_changed_fragments(tuple(unprepared))
            for fragment in unprepared:
                row = model_rows.row_of(fragment.key)
                if row >= 0 and self.row_is_visible(row):
                    self.update_row(row)

    def fragment_height(self, fragment: HistoryFragment) -> int:
        if self.widget_gone:
            return 0
        return self.rows.fragment_height(fragment, self.font(), self.viewport_width())

    def estimated_fragment_height(self, fragment: HistoryFragment) -> int:
        if self.widget_gone:
            return 0
        if not self._layout_pending:
            row = self.model_rows.row_of(fragment.key)
            if 0 <= row < len(self._heights) and self.model_rows.fragments[row] is fragment:
                height = self._heights[row]
                if height >= 0:
                    return height
        return self.rows.estimated_fragment_height(fragment, self.font(), self.viewport_width())

    def visible_fragments(self) -> tuple[HistoryFragment, ...]:
        """Fragments intersecting the viewport, cached per `(scroll_y, geometry_revision, height)`
        and computed by walking forward from the top row instead of a second `QListView::indexAt`."""
        if self.widget_gone:
            return ()
        area = self._viewport.rect()
        height = area.height()
        if height <= 0:
            return ()
        scroll_val = self._vbar.value()
        cache_key = (scroll_val, self.geometry_revision, height)
        cached = self._visible_cache
        if cached is not None and cached[0] == cache_key:
            return cached[1]
        model_rows = self.model_rows
        start = -1
        top_cached = self._top_page_cache
        if top_cached is not None and top_cached[0][:2] == (scroll_val, self.geometry_revision):
            start = top_cached[1].row_index(model_rows)
        if start < 0:
            start = self.row_at_y(scroll_val)
        if start < 0:
            result: tuple[HistoryFragment, ...] = ()
        else:
            total = model_rows.rowCount()
            row = start
            bottom_edge = area.bottom()
            while row + 1 < total:
                next_rect = self.row_rect(row + 1)
                if not next_rect.isEmpty() and next_rect.top() > bottom_edge:
                    break
                row += 1
            result = model_rows.fragments[start:row + 1]
        self._visible_cache = (cache_key, result)
        return result

    def fragment_location(self, key) -> FragmentLocation:
        row = self.model_rows.row_of(key)
        return QtRowLocation(row, self.model_rows.fragments[row]) if row >= 0 else UnloadedFragment()

    # The reader

    @property
    def follows_tail(self) -> bool:
        return self._anchored

    def _stop_scroll_momentum(self) -> None:
        """Cancel any active fling, glide, head reveal, or travel offset before an explicit jump."""
        self.cancel_head_reveal()
        self.cancel_arrival_glide()
        if not self.widget_gone:
            scroller = QScroller.scroller(self.viewport())
            if scroller.state() != QScroller.State.Inactive:
                scroller.stop()
        self._flinging = False
        self._fling_stopped = False
        self._overshoot = 0.0
        self._travel_origin = 0.0

    def destination(self) -> None:
        """Stop kinetic scroll momentum before jumping to a destination (e.g. `jump_to_latest`).

        `QtJumpBar` is a child of the window rather than the viewport so `QScroller`
        cannot swallow its tap, which also means tapping it does not stop an active
        upward fling; without `scroller.stop()` the next kinetic frame pulls the
        window straight back up off the bottom."""
        self._stop_scroll_momentum()
        super().destination()

    def apply_anchor(self, anchor: bool) -> None:
        self._anchored = anchor
        # A publication restoring a following reader (`FollowTailCommit.restore_reader`)
        # glides to rows that just arrived; a running glide lands on the end itself.
        # A view closed between scheduling this and its running has nothing to scroll.
        if anchor and not self.widget_gone and not self.gliding_to_end():
            with self.layout_scroll():
                self.follow_end()

    def keep_reader(self) -> None:
        """Flush buffered scroll motion before a `HistoryChange` opens so `reader_position`
        matches the live viewport rather than a 32 ms stale frame."""
        self._flush_reader_scroll()
        super().keep_reader()

    def moved_during_change(self, position: ReaderPosition, rows: float) -> ReaderPosition:
        """Qt's `model_rows` stay intact while async page loads await I/O and worker renders,
        so viewport-tracked positions re-anchor directly to the live top row instead of
        accumulating unbounded negative fractions across awaits."""
        return position.moved_in_live_viewport(self, rows) if not self._layout_pending else position.shifted(rows)

    @asynccontextmanager
    async def tree_change(self):
        """Qt's rows are read again from the pages once the change to them is made; a window
        torn down meanwhile has none to read. Nested `range_changed()` notifications inside an
        active `tree_change()` (such as extend + trim during `_extend_and_trim`) coalesce into
        one `show_pages()` pass when the outermost `tree_change()` exits."""
        self._tree_change_depth += 1
        try:
            yield
        finally:
            self._tree_change_depth -= 1
            if self._tree_change_depth == 0 and self.is_attached:
                self.show_pages()

    def show_rows(self) -> None:
        """Read the rows again from the history's shown pages, then the draft after them."""
        self._flush_reader_scroll()
        history = self.history
        self.model_rows.show(tuple(fragment for page in history.pages if page.display
                                   for fragment in page.shown_fragments) + self.draft
                             + tuple(block.fragment() for block in self.live_blocks))

    TILE_PREWARM_SLICE_SECONDS: ClassVar[float] = 0.002
    """Hard per-tick UI budget for pre-rasterizing off-screen tiles ahead of scrolling."""

    TILE_PREWARM_VIEWPORTS: ClassVar[float] = 4.5
    """Viewport heights ahead of the visible area kept warm in `RowPictures`."""

    TILE_PREWARM_IDLE_MS: ClassVar[int] = 16
    """Minimum quiet interval after paint before background tile prewarming starts."""

    TILE_PREWARM_SLICE_INTERVAL_MS: ClassVar[int] = 4
    """Delay between continuation prewarm slices so `start(0)` never turns prewarming into a 0 ms spin."""

    def after_paint(self, paint_elapsed_ms: float = 0.0) -> None:
        if self._hidden_or_gone:
            return
        if self.scroll_in_motion:
            # Never rasterize off-screen tiles synchronously inside `paintEvent` during
            # active drags or flings: one complex tile blows the 8.3 ms / 16.6 ms mobile
            # frame budget (measured up to 11.4 ms desktop ~= 114 ms Pixel 8a).
            return
        self._last_paint_at = monotonic()
        if not self._tile_prewarm_timer.isActive():
            self._tile_prewarm_timer.start(self.TILE_PREWARM_IDLE_MS)

    def _prewarm_tile_slice(self) -> None:
        """Rasterize off-screen `QImage` tiles in the current scroll direction within a tight
        2 ms budget so newly scrolled-in rows blit directly from `RowPictures` instead of
        running `QTextDocumentLayout::draw` synchronously inside `paintEvent`."""
        if self.widget_gone or self.scroll_in_motion or not self.isVisible():
            return
        remaining_ms = round(self.TILE_PREWARM_IDLE_MS - (monotonic() - self._last_paint_at) * 1000)
        if remaining_ms > 4:
            self._tile_prewarm_timer.start(remaining_ms)
            return
        if not self._prewarm_tiles(self.TILE_PREWARM_VIEWPORTS, self.TILE_PREWARM_SLICE_SECONDS) and not self._tile_prewarm_timer.isActive():
            self._tile_prewarm_timer.start(self.TILE_PREWARM_SLICE_INTERVAL_MS)

    def _prewarm_tiles(
        self,
        reach_viewports: float,
        slice_seconds: float,
        *,
        allow_layout: bool = True,
        max_tiles: int = 0,
    ) -> bool:
        """Rasterize off-screen tiles up to `reach_viewports` ahead within `slice_seconds`.
        Returns True when the full reach is warm, False when `slice_seconds` or `max_tiles` expired."""
        fragments = self.model_rows.fragments
        count = len(fragments)
        if count == 0 or len(self._heights) != count:
            return True
        vp = self._viewport
        vp_w, vp_h = vp.width(), vp.height()
        if vp_w <= 0 or vp_h <= 0:
            return True
        self._ensure_offsets()
        scroll_y = self._vbar.value()
        total_h = self._offsets[count]
        if total_h <= 0:
            return True
        first = max(0, bisect_right(self._offsets, max(0, scroll_y)) - 1)
        last = min(count - 1, bisect_right(self._offsets, min(total_h - 1, scroll_y + vp_h - 1)) - 1)
        direction = self._last_scroll_direction
        ratio = vp.devicePixelRatioF()
        self.rows.pictures.adapt_pixel_ratio(ratio)
        bytes_per_logical_px = max(1.0, ceil(vp_w * ratio) * 4.0 * max(1.0, ratio))
        max_prewarm_px = int((self.rows.pictures.limit * 0.35) / bytes_per_logical_px)
        reach = min(int(vp_h * reach_viewports), max(vp_h, max_prewarm_px))
        rows = range(first - 1, -1, -1) if direction < 0 else range(last + 1, count)
        from_bottom = direction < 0
        font = self.font()
        img_format = widget_backing_format(self)
        bg_hex, bg_color, _fg = self.rows._theme_colours()
        palette = self.palette()
        header_width = self.rows.layout_width(vp_w)
        sticky = self.sticky_header
        deadline = monotonic() + slice_seconds
        covered = 0
        for row in rows:
            if covered >= reach:
                return True
            h = self._heights[row]
            if h <= 0:
                continue
            fragment = fragments[row]
            if allow_layout and (dividers := fragment.pinned_dividers):
                sticky.pinned_height(dividers, header_width)
                if monotonic() >= deadline:
                    return False
            finished = self.rows.prewarm_row_tiles(
                fragment, font, vp_w, h, ratio, img_format, bg_hex, bg_color, palette,
                from_bottom=from_bottom, deadline=deadline, allow_layout=allow_layout, max_tiles=max_tiles,
            )
            if not finished:
                return False
            covered += h
        return True

    def _commit_layout_preserving_viewport(
        self,
        mutate: Callable[[], None],
        *,
        force_repaint: bool = False,
        start_prewarm: bool = False,
    ) -> None:
        """Apply a geometry/row mutation and synchronous layout while suppressing intermediate
        `scrollContentsBy` repaints; when visible row screen coordinates are identical before
        and after, preserve `_painted_geometry_revision` with zero full-viewport repaint."""
        if self.widget_gone:
            return
        self._flush_reader_scroll()
        was_clean = (
            not force_repaint
            and not self.has_active_arrivals
            and self._painted_geometry_revision == self._geometry_revision
        )
        before_visible = self.visible_geometry_snapshot() if was_clean else ()
        with self._deferring_splice_repaint():
            mutate()
            spliced = self._splice_needs_repaint
            self.request_reader_layout()
        after_visible = self.visible_geometry_snapshot() if was_clean else ()
        if was_clean and before_visible and after_visible == before_visible:
            self._painted_geometry_revision = self._geometry_revision
            if start_prewarm and not self.actively_scrolling and not self._tile_prewarm_timer.isActive():
                self._last_paint_at = 0.0
                self._tile_prewarm_timer.start(0)
        elif force_repaint or spliced or was_clean:
            self.viewport().update()

    def show_pages(self) -> None:
        """The rows as the pages show them now, laid out with the reader kept on their message.
        When rows prepend strictly above the viewport and layout compensation leaves every visible
        row at identical screen coordinates, preserve `_painted_geometry_revision` so `scrollContentsBy`
        keeps 100% GPU-blitted scrolling with zero full-viewport repaint."""
        self._commit_layout_preserving_viewport(self.show_rows, start_prewarm=True)

    def request_reader_layout(self) -> None:
        """One prefix-sum layout now, keeping the reader on their message and answering the
        change that asked for it. Wrapping layout and reader placement in one `layout_scroll()`
        keeps scrollbar clamping from firing `scrolled()` as a fake reader move."""
        self._flush_reader_scroll()
        answered = self.history_change.layout_requests
        with self.layout_scroll():
            self.execute_layout()
            self._top_page_cache = None
            self._visible_cache = None
            self.place_layout_reader()
            self._reflowed = False
        self.history_change.finish_layout(answered)
        self.repin_header()

    def show_draft(self, fragments: tuple[HistoryFragment, ...]) -> None:
        """Core's CLI draft as rows after the history (none clears it); new draft rows arrive smoothly."""
        if not fragments and not self.draft:
            return
        existing = {fragment.key for fragment in self.draft}
        new_fragments = tuple(fragment for fragment in fragments if fragment.key not in existing)
        self.draft = fragments
        if new_fragments:
            self.arrive_fragments(new_fragments, live=True)
        self.show_pages()

    def show_live(self, block: QtLiveBlock) -> None:
        """A turn's live block as a row after the history and the draft, arriving smoothly."""
        self.live_blocks.append(block)
        self.arrive_fragments((block.fragment(),), live=True)
        self.live_changed()

    def live_changed(self) -> None:
        """A live block grew or left: read the rows again, following the end if the reader was."""
        self.show_pages()

    def live_speaker(self) -> Speaker:
        return self.configuration_scope.thread_identity.speaker()

    def drop_live(self, block: QtLiveBlock) -> None:
        if block in self.live_blocks:
            self.live_blocks.remove(block)
            self.clear_live_seen((block.fragment().source_identity,))
            self.live_changed()

    def retire_live(self, blocks) -> None:
        """Remove live blocks covered by saved history in one row update."""
        retired = set(blocks)
        kept = [block for block in self.live_blocks if block not in retired]
        if len(kept) != len(self.live_blocks):
            self.live_blocks = kept
            self.clear_live_seen(block.fragment().source_identity for block in retired)
            self.show_pages()

    def live_in_viewport(self, candidates) -> bool:
        """Whether any candidate live block currently draws inside the visible viewport."""
        if self._hidden_or_gone:
            return False
        candidate_set = set(candidates)
        positions = {block.position for block in self.live_blocks if block in candidate_set}
        if not positions:
            return False
        return any(
            event.position in positions
            for fragment in self.visible_fragments()
            for event in fragment.events
        )

    def committed_pages_changed(self) -> None:
        """Saved pages' shown fragments changed: redraw rows.
        Live blocks stay until `BoundView` retires the ones saved history actually covers."""
        if self._tree_change_depth == 0:
            self.show_pages()

    @property
    def history_lock(self) -> asyncio.Lock:
        return self._history_lock

    def _apply_opaque_background(self) -> None:
        """Keep `QPalette.Window` and `QPalette.Base` opaque on the window and viewport so
        `QWidgetPrivate::isOpaque()` stays True across theme switches."""
        bg = QColor(BackgroundColour.rgb(self.rows.renderer.scheme).hex)
        for widget in (self, self._viewport):
            QtLineRenderer.apply_palette(
                widget, {QPalette.ColorRole.Window: bg, QPalette.ColorRole.Base: bg}
            )

    def restyle_rows(self) -> None:
        if not self.widget_gone:
            self._apply_opaque_background()
            self.rows.restyle()
            self.rows_changed(force_repaint=True)

    def rows_repainted(self, rows: tuple[int, ...] = ()) -> None:
        """Prepared rows, or a header the pin waited on, landed at the height they had."""
        super().rows_repainted(rows)
        if rows:
            self.repin_header()

    def showEvent(self, event) -> None:  # type: ignore[override]
        """A hidden tab that deferred a latest jump, resize or background measure resumes once shown."""
        super().showEvent(event)
        if self._viewport_resize_pending:
            self._apply_viewport_width_change()
        if self.rows._unmeasured and not self.rows._scroll_paused and not self.rows._measure_timer.isActive():
            self.rows._measure_timer.start()
        self.request_preparation()
        if self.jump_bar.isVisible():
            self._place_jump_bar()

    def hideEvent(self, event) -> None:  # type: ignore[override]
        super().hideEvent(event)
        self.actively_scrolling = False
        self._settle_timer.stop()
        self.app.set_scroll_active(self, False)
        self._tile_prewarm_timer.stop()
        self.rows._measure_timer.stop()

    def _layout_for_resize(self) -> None:
        """Reflow a visible width resize through `request_reader_layout()` so scrolled-up
        readers keep their anchored message, scrollbar clamping cannot fire a fake `scrolled()`,
        and the sticky header repins at the new width in one pass."""
        self._last_viewport_width = self._viewport.width()
        self._viewport_resize_pending = False
        self._viewport_resize_timer.stop()
        self.request_reader_layout()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        """A window that follows the latest message stays on it when its height changes: the
        composer replacing its placeholder (the first of a kind is built at a height the
        estimate missed), a keyboard, a pane. The scroll range grows with the height lost and
        the offset stayed, so the last message sat that much below the fold with no jump bar
        offered (2026-11-22, a thread opened on a scratch bus: 106 px short, following)."""
        super().resizeEvent(event)
        if self.jump_bar.isVisible():
            self._place_jump_bar()
        self.keep_tail_after_resize(event.oldSize().height(), event.size().height())

    def keep_tail_after_resize(self, was: int, now: int) -> None:
        if was != now and self.follows_tail and not self.widget_gone:
            self.follow_latest()

    def apply_measured_rows(self, updates: list[tuple[int, int, int]]) -> None:
        """Commit background height measurements after flushing pending reader scroll so
        `request_reader_layout()` anchors against pre-update geometry. Preserves
        `_painted_geometry_revision` without forcing a full-viewport repaint whenever
        off-screen height adjustments leave every visible row at identical screen coordinates."""
        if not updates or self.widget_gone:
            return

        def _apply() -> None:
            for row, height, extent in updates:
                self._set_row_geometry(row, height, extent, False)

        self._commit_layout_preserving_viewport(_apply)

    def rows_changed(self, *, force_repaint: bool = False) -> None:
        """Prepared rows changed height: lay them out again; the layout keeps the reader's
        message. A destroyed window has no reader to serve."""
        if not self.widget_gone:
            self._commit_layout_preserving_viewport(self.schedule_layout, force_repaint=force_repaint)

    @property
    def reads_end(self) -> bool:
        """A reader who follows the end sees the last rows after a layout. One who does not stays
        where they are, although a view whose rows all fit (a collapsed message) is at its end:
        measured from its last row, the rows that grew in front of the reader were estimates."""
        return self.follows_tail

    def reader_row(self) -> int:
        """Resolve the scrolled-up reader's anchored fragment row in O(1) even when width
        reflow just reset `_heights` to `-1` (where `row_at_y()` would fall back to `count - 1`)."""
        count = len(self.model_rows.fragments)
        if count == 0:
            return 0
        if self.reads_end:
            return count - 1
        row = self.reader_position.anchor_row(self.model_rows.row_of)
        if row >= 0:
            return row
        return super().reader_row()

    @property
    def at_tail_end(self) -> bool:
        """Qt's pixel scroll bar keeps END_SLACK around the bottom (`VirtualRowView.at_end`)."""
        return self.at_end

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802 - Qt virtual method name
        """Pin the sticky header synchronously before blitting the viewport so the header tracks
        every scroll offset with zero 1-frame timer lag and `floating_covers()` sees its exact
        geometry for this frame."""
        if self._defer_splice_repaint:
            return
        if not self.widget_gone:
            self.sticky_header.pin(self.top_message_header())
        super().scrollContentsBy(dx, dy)

    def scrolled(self, value: int) -> None:
        """The reader moved: join or leave the end, keep the sticky header locked, and schedule
        heavier lookahead/preparation/read-marking on the next display frame."""
        self._schedule_scroll_frame()
        moved, self._scrolled_to = value - self._scrolled_to, value
        if self._restoring:
            return
        if moved and self.tap_highlight is not NO_TAP_HIGHLIGHT:
            # The reader scrolled; the window's own placement of what the tap opened is not that.
            self._clear_tap_highlight()
        if not self.at_end and self.follows_tail:
            self.release_anchor()
        self._reader_moved += moved
        self._reader_position_dirty = True
        self._reader_scrolled = True

    _reader_scrolled = False
    _reader_position_dirty = False
    _reader_moved = 0
    _scrolled_to = 0

    def _flush_reader_scroll(self) -> None:
        """Commit pending scroll movement into `reader_position` before a row splice or layout
        runs `place_layout_reader()`, so an arrival or worker batch landing inside the 16 ms
        `_scroll_frame_timer` window cannot snap the reader back to their pre-scroll position."""
        if self._reader_position_dirty:
            self._reader_position_dirty = False
            moved, self._reader_moved = self._reader_moved, 0
            self.record_reader_scroll(moved)

    SCROLL_FRAME_INTERVAL_MS: ClassVar[int] = 32
    """Coarse-timer cadence for lookahead/preparation during active kinetic scroll so it never
    fights `QScroller`'s 120 Hz vsync ticks."""

    def _schedule_scroll_frame(self) -> None:
        if not self._scroll_frame_pending:
            self._scroll_frame_pending = True
            interval = (
                self.SCROLL_FRAME_INTERVAL_MS
                if self.actively_scrolling
                else max(1, round(self.animation_clock.frame_interval * 1000))
            )
            self._scroll_frame_timer.start(interval)

    def _scroll_frame(self) -> None:
        """One display frame's scroll response: reader position, lookahead, and viewport
        preparation. Runs `prepare_viewport` inline instead of arming a second 0ms `_prepare_timer`
        on every scroll frame (~212 redundant timer starts in 5s); `scrollContentsBy` already
        pinned the sticky header synchronously for reader-driven scroll."""
        self._scroll_frame_pending = False
        if self._reader_scrolled:
            self._reader_scrolled = False
            self._flush_reader_scroll()
            was_preparing = self._preparing
            self._preparing = True
            try:
                self.respond_to_scroll(self._vbar.value())
            finally:
                if not was_preparing:
                    self._prepare_timer.stop()
            self.prepare_viewport()
        else:
            self.repin_header()

    _flinging = False

    def reveal_head_at(self, point: QPoint) -> bool:
        """A tap at ``point`` (viewport coordinates): when the tapped message's head is above
        the viewport, glide it up to the top. A head already on screen stays where it is,
        as in Textual (`reveal_message_head`). Whether it moved the rows."""
        tapped_row = self.row_at_point(point)
        if tapped_row < 0:
            return False
        model_rows = self.model_rows
        head = model_rows.fragments[tapped_row].message_head(model_rows.fragments)
        row = model_rows.row_of(head.key)
        if row < 0:
            return False
        top = self.row_rect(row).top()
        if top >= 0:
            return False
        return self.start_head_reveal(self.scroll_y + top)

    @property
    def scroll_in_motion(self) -> bool:
        """Whether a finger, wheel, or scrollbar is actively moving the rows. A message
        arriving and nudging the view is not: what that view shows asks at once."""
        return self.actively_scrolling or self._settle_timer.isActive()

    def when_scroll_idle(self, callback: Callable[[], None]) -> None:
        """Run `callback` now when idle, or once the active drag, fling, or wheel scroll settles."""
        if not self.scroll_in_motion:
            callback()
            return
        if callback not in self._scroll_idle_callbacks:
            self._scroll_idle_callbacks.append(callback)

    def _flush_scroll_idle_callbacks(self) -> None:
        if self.widget_gone or self.scroll_in_motion:
            return
        if not self._scroll_idle_callbacks:
            return
        pending = tuple(self._scroll_idle_callbacks)
        self._scroll_idle_callbacks.clear()
        for callback in pending:
            callback()

    def _start_idle_tile_prewarm(self) -> None:
        """Arm idle tile+header prewarming once scroll motion stops on a visible window."""
        if self.widget_gone or self.scroll_in_motion:
            return
        if not self.isVisible() or self._tile_prewarm_timer.isActive():
            return
        self._last_paint_at = 0.0
        self._tile_prewarm_timer.start(self.TILE_PREWARM_IDLE_MS)

    def _on_scroller_state(self, state) -> None:
        """A finger taking the rows stops a head reveal; a press that stops a fling is
        remembered, so its release is not read as a tap on a row. Notification checks and
        read-marking wait until the finger's motion settles; animations never do."""
        scrolling = state in (QScroller.State.Dragging, QScroller.State.Scrolling)
        was_scrolling = self.actively_scrolling
        self.actively_scrolling = scrolling
        self.rows.set_scroll_paused(scrolling)
        if scrolling and not was_scrolling:
            self._tile_prewarm_timer.stop()
            self.app.set_scroll_active(self, True)
            HEAP.reader_moved()
        elif was_scrolling and not scrolling:
            HEAP.reader_still()
        if state in (QScroller.State.Pressed, QScroller.State.Dragging):
            self.cancel_head_reveal()
        if state == QScroller.State.Pressed:
            self._fling_stopped = self._flinging
        self._flinging = state == QScroller.State.Scrolling
        if state == QScroller.State.Inactive:
            self._overshoot = 0.0
            self._travel_origin = 0.0
        if was_scrolling and not scrolling:
            if self._settle_timer.isActive():
                self._settle_timer.stop()
                self._settle()
            else:
                self.request_preparation()
            self.app.set_scroll_active(self, False)
            self._flush_scroll_idle_callbacks()
            self._start_idle_tile_prewarm()

    _travel_origin = 0.0
    """How far layout has moved the reader since the finger now scrolling them came down.
    QScroller plans a drag or a fling in scroll offsets it read when the finger came down;
    rows landing above the reader move every offset, so its next frame put the reader back
    on the old offset, a page of rows away. It is answered in offsets taken from this
    origin, which layout does not move (`viewportEvent`, `shift_travel`)."""

    _EV_PAINT: ClassVar[QEvent.Type] = QEvent.Type.Paint
    _EV_RESIZE: ClassVar[QEvent.Type] = QEvent.Type.Resize
    _EV_MOVE: ClassVar[QEvent.Type] = QEvent.Type.Move
    _EV_SCROLL: ClassVar[QEvent.Type] = QEvent.Type.Scroll
    _EV_SCROLL_PREPARE: ClassVar[QEvent.Type] = QEvent.Type.ScrollPrepare

    def viewportEvent(self, event: QEvent) -> bool:  # type: ignore[override]
        """Handle viewport Resize/Move (keeping the overlay scrollbar, jump bar, and pinned
        header aligned with zero Python `eventFilter` on the viewport) and QScroller's Scroll
        events (overshoot detection plus travelling-finger origin offset)."""
        kind = event.type()
        if kind == self._EV_PAINT:
            return super().viewportEvent(event)
        if kind == self._EV_RESIZE:
            self._floating_covers_cache = None
            width = self._viewport.width()
            if not self._layout_pending:
                if width > 0 and width != self._last_viewport_width:
                    if self._last_viewport_width == 0:
                        self._last_viewport_width = width
                    elif not self._viewport_resize_pending:
                        self._viewport_resize_pending = True
                        self._viewport_resize_timer.start()
                self.repin_header()
            if self.jump_bar.isVisible():
                self._place_jump_bar()
            overlay = self._overlay_scrollbar
            if overlay is not None and overlay.thickness:
                overlay.place()
            return super().viewportEvent(event)
        if kind == self._EV_MOVE:
            self._floating_covers_cache = None
            overlay = self._overlay_scrollbar
            if overlay is not None and overlay.thickness:
                overlay.place()
            return super().viewportEvent(event)
        if kind == self._EV_SCROLL:
            self.overshot(event.overshootDistance().y())
            origin = self._travel_origin
            if origin:
                return super().viewportEvent(QScrollEvent(
                    event.contentPos() + QPointF(0, origin), event.overshootDistance(), event.scrollState()))
            return super().viewportEvent(event)
        origin = self._travel_origin
        if not origin:
            return super().viewportEvent(event)
        handled = super().viewportEvent(event)
        if handled and kind == self._EV_SCROLL_PREPARE:
            event.setContentPosRange(event.contentPosRange().translated(0, -origin))
            event.setContentPos(event.contentPos() - QPointF(0, origin))
        return handled

    def shift_toolkit_travel(self, rows: float, destination: float) -> None:
        """A finger's drag or fling goes on from the same rows at the same speed. QScroller
        prepares again from the moved origin: a fling it had planned to end at the loaded edge
        is planned again at its present speed, into the rows that landed."""
        scroller = QScroller.scroller(self.viewport())
        if scroller.state() != QScroller.State.Inactive:
            self._travel_origin += rows
            scroller.resendPrepareEvent()

    def overshot(self, distance: float) -> None:
        """A finger (or a fling's momentum) pulled the rows past an edge: the content can't
        move, so no scroll travel is measured, yet the reader asked for more. Each pull
        further past it asks the shared lookahead for that edge's next page, as a wheel
        step at an edge does (`wheelEvent`)."""
        further = abs(distance) - abs(self._overshoot)
        self._overshoot = distance
        if distance and further > 0:
            # In this window's rows, which are pixels, as every other travel it reports.
            self.lookahead.request_boundary(-further if distance < 0 else further)

    def wheelEvent(self, event) -> None:  # type: ignore[override]
        """Ctrl+Wheel zooms the whole UI; otherwise a wheel at an edge asks for the next page."""
        if self.app.handle_font_zoom_wheel(event):
            return
        pixels = event.pixelDelta().y()
        row_delta = (-pixels / max(1, self._font_line_spacing()) if pixels else
                     -event.angleDelta().y() / 120 * QApplication.wheelScrollLines())
        reader = self.surface_at(event.position().toPoint())
        if reader is not None and reader.scroll_rows(row_delta):
            self._stop_scroll_momentum()
            self.release_anchor()
            event.accept()
            return
        rows = row_delta * self._font_line_spacing()
        if not self.lookahead.request_boundary(rows):
            super().wheelEvent(event)

    def row_painted(self, fragment: HistoryFragment, rect: QRect) -> None:
        """A row whose text is on screen, beyond its header line, was seen.

        Uses integer viewport-height bounds and cached `lineSpacing` (invalidated in
        `changeEvent(FontChange)`) so the delegate's per-row `paint` skips `QRect`
        and `QFontMetrics` allocations on every visible row during 120 Hz scroll."""
        vp_h = self._viewport.height()
        top = rect.top()
        bottom = rect.bottom()
        if vp_h <= 0 or bottom < top:
            return
        if top >= 0 and bottom < vp_h:
            self.history.retain_painted(fragment)
            return
        shown_top = top if top > 0 else 0
        shown_bottom = bottom if bottom < vp_h - 1 else vp_h - 1
        if shown_bottom - shown_top + 1 > 2 * self._font_line_spacing():
            self.history.retain_painted(fragment)

    def _font_line_spacing(self) -> int:
        """Cached `QFontMetrics(self.font()).lineSpacing()`; invalidated on `FontChange`."""
        cached = self._cached_font_line_spacing
        if cached is not None:
            return cached[1]
        font = self.font()
        spacing = QFontMetrics(font).lineSpacing()
        self._cached_font_line_spacing = (QFont(font), spacing)
        return spacing

    # Frames

    def request_preparation(self) -> None:
        if not self._preparing and not self.widget_gone:
            self._preparing = True
            self._prepare_timer.start()

    def prepare_viewport(self) -> None:
        self._preparing = False
        if not self.isVisible():
            return
        for history in tuple(self.histories):
            history.prepare_viewport()

    def _schedule_settle(self) -> None:
        """Record the latest scroll timestamp and arm the settle timer once instead of
        mutating Qt's C++ timer heap on every scroll frame (~187 restarts in 5s)."""
        self._last_scroll_at = monotonic()
        if not self._settle_timer.isActive():
            self._tile_prewarm_timer.stop()
            self.app.set_scroll_active(self, True)
            self._settle_timer.start(int(self.lookahead.idle_seconds * 1000))

    def _on_settle_timer(self) -> None:
        if self.widget_gone:
            return
        remaining_ms = round(self.lookahead.idle_seconds * 1000 - (monotonic() - self._last_scroll_at) * 1000)
        if remaining_ms > 15:
            self._settle_timer.start(remaining_ms)
            return
        if not self.actively_scrolling:
            self.app.set_scroll_active(self, False)
        self._settle()
        self._flush_scroll_idle_callbacks()
        self._start_idle_tile_prewarm()

    def after_source_presented(self, callback, *arguments) -> None:
        QTimer.singleShot(0, partial(callback, *arguments))

    # The reader window contract's measurements Qt keeps by row instead

    def top_page(self) -> QtTopRow:
        """The row under the viewport's top edge, with the block and line of its fragment
        there: Qt measures that by pixel, where Textual counts cells. Cached per
        `(scroll_y, geometry_revision, viewport_width)` so `record_reader_scroll` and
        `repin_header` in the same frame share one `QListView::indexAt`."""
        if self.widget_gone:
            return QtTopRow()
        area = self._viewport.rect()
        scroll_val = self._vbar.value()
        cache_key = (scroll_val, self.geometry_revision, area.width())
        cached = self._top_page_cache
        if cached is not None and cached[0] == cache_key:
            return cached[1]
        top_row = self.row_at_y(scroll_val)
        if top_row < 0:
            result: QtTopRow = QtTopRow()
        else:
            rect = self.row_rect(top_row)
            if rect.height() <= 0:
                result = QtTopRow()
            else:
                result = QtRowUnderTop(self, self.model_rows.fragments[top_row], rect.left(),
                                       self.rows.layout_width(rect.width()), -rect.top(), rect.height(), top_row)
        self._top_page_cache = (cache_key, result)
        return result

    def message_top(self, key) -> float | None:
        """Qt keeps rows by pixel: the row's top under the viewport, plus the offset."""
        model_rows = self.model_rows
        row = model_rows.row_of(key)
        if row < 0:
            return None
        return self.scroll_y + self.row_rect(row).top()

    def holds(self, item) -> bool:
        """Whether `item` is a page this window draws."""
        return any(item is page for page in self.drawn_pages())

    def drawn_pages(self) -> Iterator[QtPage]:
        return (page for history in self.histories for page in history.pages if page.display)

