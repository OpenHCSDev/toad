"""Qt history row formatting, document layout, inline preparation, and cached tile painting."""

from __future__ import annotations

from dataclasses import dataclass, field
from math import ceil, floor
from time import monotonic

from PySide6.QtCore import QRect, QRectF, QSize
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QFont,
    QFontMetrics,
    QFontMetricsF,
    QImage,
    QPainter,
    QPalette,
    QRegion,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
)
from PySide6.QtWidgets import QWidget
from agent_comms.messaging.surface_provider import CommsSurfaceProvider
from pyqt_reactive.widgets.virtual_rows import HtmlRow, RowFormatting, RowPreparer
from toad.arrivals import SETTLED_ARRIVAL, ViewportArrivalState
from toad.client.fragment_parts import Shown
from toad.client.fragments import HistoryFragment
from toad.client.line_blocks import (
    BlockPreparation,
    Divider,
    LineBlock,
    PreparedSummaryFit,
)
from toad.client.presentation_budget import PresentationBudget
from toad.client.row_preparation import HoldsRows, RowsAsked
from toad.markdown_links import LinkContext
from toad.patch import PREFORMATTED, DiffSettings
from toad.client.line_blocks import MeasuredSummaryFit
from toad.qt.lines import QtLineRenderer
from toad.qt.row_tiles import (
    ABSENT_DIRECT_PAINT_CLIP,
    DirectPaintClip,
    RowPictures,
    painter_backing_format,
    resolve_backing_format,
)
from toad.qt.surface_document import QtSurfaceDocument
from toad.qt.tap_highlight import TapHighlight
from collections import OrderedDict
from collections.abc import Callable, Hashable, Iterator
from functools import cached_property, partial
import math
import time

import shiboken6
from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from pyqt_reactive.widgets.virtual_rows import PendingRow
from toad.qt.application_state import settled_states
from toad.qt.qt_types import single_shot_timer
from toad.qt.virtual_scroll import DetachedCanvas, VirtualRowCanvas
from toad.render_backend import Renderer, RenderTask
from ui_theme.scheme import BackgroundColour, ColourScheme, ForegroundColour

_WORKER_RENDERER: tuple[tuple[ColourScheme, LinkContext, DiffSettings], QtLineRenderer] | None = None


def _cached_worker_renderer(
    scheme: ColourScheme, links: LinkContext, diff: DiffSettings,
) -> QtLineRenderer:
    """Reuse one `QtLineRenderer` per persistent render worker process across batches when
    `(scheme, links, diff)` is unchanged instead of rebuilding `MarkdownIt` on every row."""
    global _WORKER_RENDERER
    key = (scheme, links, diff)
    cached = _WORKER_RENDERER
    if cached is not None and cached[0] == key:
        return cached[1]
    renderer = QtLineRenderer(scheme, links, diff)
    _WORKER_RENDERER = (key, renderer)
    return renderer


@dataclass(frozen=True)
class QtRowPreparation(BlockPreparation):
    """One Qt row's immutable presentation declarations, safe across either transport."""

    scheme: ColourScheme
    links: LinkContext
    diff: DiffSettings
    width: int
    summary_fit: PreparedSummaryFit = field(kw_only=True)
    headed: int
    """How many of the row's first blocks are also rendered each on its own (`RenderedRow.leading`)."""
    pinned: tuple[Divider, ...]
    """The header the row pins, rendered on its own (`RenderedRow.pinned`): it need not be one of
    the row's blocks (a later part of a message pins a header only its first part draws)."""
    trailing: int = 0
    """How many trailing status blocks sit at the end of `self.blocks`; splitting them lets a
    notification answer update the 1-line footer inline without re-rendering Markdown body HTML."""

    def render(self, renderer: QtLineRenderer | None = None) -> RenderedRow:
        base = renderer if renderer is not None else _cached_worker_renderer(self.scheme, self.links, self.diff)
        bound = base.at_width(self.width, summary_fit=self.summary_fit)
        per_block = tuple(bound.project_value(block) for block in self.blocks)
        providers = tuple(provider for _index, group in self.surface_slots for provider in group)
        return RenderedRow.from_blocks(
            self.blocks,
            per_block,
            bound.project_value,
            headed=self.headed,
            pinned=self.pinned,
            trailing=self.trailing,
        ).with_surfaces(providers)


@dataclass(frozen=True)
class RenderedRow(HtmlRow):
    """A history row as a render process hands it back: everything the window reads of the
    row's rendering. The UI process renders nothing."""

    leading: tuple[str, ...]
    """Each leading block's rich text alone, in order: what the pin measures to place the
    window's top row among the row's header blocks."""
    pinned: tuple[tuple[Divider, str], ...]
    """Each header the row pins, and its rich text."""
    prefix_html: str = ""
    """Everything in `html` before the trailing status blocks, reused across status updates."""
    blocks_html: tuple[str, ...] = ()
    """Per-block HTML in block order so width changes recompose only width-sensitive blocks."""

    @classmethod
    def from_blocks(
        cls,
        blocks: tuple[LineBlock, ...],
        per_block: tuple[str, ...],
        render_header: Callable[[Divider], str],
        *,
        headed: int,
        pinned: tuple[Divider, ...],
        trailing: int,
    ) -> RenderedRow:
        full_html = "".join(per_block)
        prefix_html = (
            "".join(per_block[:len(per_block) - trailing])
            if 0 < trailing <= len(per_block)
            else full_html
        )
        pinned_out: list[tuple[Divider, str]] = []
        for header in pinned:
            rendered_header: str | None = None
            for i, block in enumerate(blocks):
                if block == header:
                    rendered_header = per_block[i]
                    break
            if rendered_header is None:
                rendered_header = render_header(header)
            pinned_out.append((header, rendered_header))
        return cls(full_html, per_block[:headed], tuple(pinned_out), prefix_html, per_block)

    def recompose_for_width(
        self,
        blocks: tuple[LineBlock, ...],
        renderer: QtLineRenderer,
        *,
        headed: int,
        pinned: tuple[Divider, ...],
        trailing: int,
    ) -> RenderedRow | None:
        """Rebuild this row at a new layout width by reusing width-independent block HTML
        and re-rendering only width-sensitive inline blocks (`Divider`, `Summary`). Returns
        ``None`` if any block requires worker-side width rendering (e.g. `Patch`)."""
        if len(self.blocks_html) != len(blocks):
            return None
        recomposed: list[str] = []
        for block, existing in zip(blocks, self.blocks_html):
            updated = block.recompose_for_width(existing, renderer)
            if updated is None:
                return None
            recomposed.append(updated)
        assembled = RenderedRow.from_blocks(
            blocks,
            tuple(recomposed),
            lambda header: header.inline_html(renderer),
            headed=headed,
            pinned=pinned,
            trailing=trailing,
        )
        return self._with_rendered(assembled)

    def _with_rendered(self, assembled: RenderedRow) -> RenderedRow:
        return assembled

    def with_status_tail(self, trailing_parts: tuple[str, ...]) -> RenderedRow:
        """Replace the trailing status block HTML in place while preserving surfaces."""
        trailing_html = "".join(trailing_parts)
        blocks_html = (
            (*self.blocks_html[:-len(trailing_parts)], *trailing_parts)
            if len(self.blocks_html) >= len(trailing_parts)
            else self.blocks_html
        )
        return self._with_rendered(
            RenderedRow(
                self.prefix_html + trailing_html,
                self.leading,
                self.pinned,
                self.prefix_html,
                blocks_html,
            )
        )

    def with_surfaces(self, providers: tuple[CommsSurfaceProvider, ...]) -> RenderedRow:
        if not providers:
            return self
        return RenderedSurfaceRow(
            self.html, self.leading, self.pinned, self.prefix_html, self.blocks_html, providers=providers,
        )


@dataclass(frozen=True, kw_only=True)
class RenderedSurfaceRow(RenderedRow):
    """Native attachments precede the footer that notification updates patch in place."""

    providers: tuple[CommsSurfaceProvider, ...]

    def _with_rendered(self, assembled: RenderedRow) -> RenderedRow:
        return assembled.with_surfaces(self.providers)

    def fill(self, document: QtSurfaceDocument) -> None:
        document.setHtml(self.prefix_html)
        for provider in self.providers:
            document.append_provider(provider)
        trailing_html = self.html[len(self.prefix_html):]
        if trailing_html:
            cursor = QTextCursor(document)
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertBlock()
            cursor.setCharFormat(QTextCharFormat())
            cursor.insertHtml(trailing_html)


@dataclass(frozen=True)
class QtHistoryRowBatchRenderTask(RenderTask[tuple[RenderedRow, ...]]):
    """Rows the shared pager asks be prepared ahead of drawing them, submitted through the
    launch's `app.render_processes` as Textual's `TranscriptLinesBatchRenderTask` is.

    The task carries each row's presentation declarations and nothing else; its result is
    one formatting per row, in order. Which cache key a formatting lands under is the
    delegate's own fact and never crosses the process boundary: a key that went to a worker
    and came back was a copy that no longer matched the one the delegate asks under, so
    every prepared row was dropped, rendered again inside the UI process, measured as an
    estimate and laid out again when that second render landed (a 229-row scroll-back:
    490 rows rendered twice, about 130 whole layouts).
    """

    rows: tuple[QtRowPreparation, ...]

    def execute(self) -> tuple[RenderedRow, ...]:
        renderer: QtLineRenderer | None = None
        last_key: tuple[ColourScheme, LinkContext, DiffSettings] | None = None
        results: list[RenderedRow] = []
        for preparation in self.rows:
            key = (preparation.scheme, preparation.links, preparation.diff)
            if renderer is None or key != last_key:
                renderer = _cached_worker_renderer(preparation.scheme, preparation.links, preparation.diff)
                last_key = key
            results.append(preparation.render(renderer))
        return tuple(results)

    def result_size(self, result: tuple[RowFormatting, ...]) -> int:
        return 64 * (len(result) + 1)


@dataclass(frozen=True)
class PreparedOnFill(RowFormatting):
    """A row's formatting prepared only when a measurement needs it: one that answers from its
    cache never resolves it, so it never pays for the preparation. What it resolves to may be
    the row's pending stand-in, which the measurement estimates instead of laying out."""

    prepare: Callable[[], RowFormatting]

    def resolved(self) -> RowFormatting:
        return self.prepare().resolved()

    def fill(self, document: QTextDocument) -> None:
        self.prepare().fill(document)


class RowMetrics:
    """A row key's laid-out size and horizontal extent at one width."""

    __slots__ = ("size", "extent")

    def __init__(self, size: QSize | None = None, extent: int | None = None) -> None:
        self.size = size
        self.extent = extent

    def extent_or(self, width: int):
        """Return the recorded row extent or the fallback viewport width."""
        return width if self.extent is None else self.extent

    def record_initial_size(self, width: int, owner: HistoryRowDelegate, doc_size) -> None:
        """Record the first measured QSize for this row metrics entry if not yet cached."""
        if self.size is None:
            self.size = QSize(width, math.ceil(doc_size.height()) + owner.ROW_PADDING)

class RowSize:
    """One row slot's measured size at the current font and width, and its preparation key."""

    __slots__ = ("key", "size", "font", "estimated", "row")

    def __init__(self, key: Hashable, size: QSize | None, font: QFont, estimated: bool = False, row: int = -1) -> None:
        self.key = key
        self.size = size
        self.font = font
        self.estimated = estimated
        self.row = row

    def measured_metrics(self, width: int, owner: HistoryRowDelegate):
        """Return (height, hinted_width, estimated) when this row size is populated."""
        if self.size is not None:
            return (self.size.height(), owner.hinted_width(self.key, width), self.estimated)
        return None

    def usable_row(self, measured: bool) -> RowSize | None:
        """Return this row size entry when present and acceptable under the measured filter."""
        if self.size is None or (measured and self.estimated):
            return None
        return self

    def usable_size(self, measured: bool) -> QSize | None:
        """Return the kept QSize when present and acceptable under the measured filter."""
        if self.size is None or (measured and self.estimated):
            return None
        return self.size

_STANDALONE_SHOWN = Shown(read_at=0.0)


class HistoryRowDelegate(HoldsRows):
    """Each fragment's line blocks as Qt rich text, rendered on the worker pool at the row's
    width (dividers fill it); a row paints plain text until prepared, and cached `QImage` tiles
    once prepared. Active tap highlights paint the tapped row's live `QTextDocument` with
    inverted character selections directly over the clicked text instead of drawing boxes.
    `ROW_PADDING = 0` is inherited from `RowDocumentStore` so message parts meet seamlessly."""

    def __init__(self, renderer: QtLineRenderer, pictures: RowPictures, processes: Renderer) -> None:
        self.view: DetachedCanvas | VirtualRowCanvas = DetachedCanvas()
        self.preparing = True
        self._stopped = False
        self._scroll_paused = False
        self._deferred_viewport_update = False
        self._prepared: OrderedDict[Hashable, RowFormatting] = OrderedDict()
        self._pending: set[Hashable] = set()
        self._documents: OrderedDict[tuple[Hashable, int], QtSurfaceDocument] = OrderedDict()
        self._metrics: OrderedDict[Hashable, dict[int, RowMetrics]] = OrderedDict()
        self._viewport_update_timer = single_shot_timer(self._update_viewport, 16)
        self._row_sizes: list[RowSize | None] = []
        self._row_size_keys: dict[Hashable, list[RowSize]] = {}
        self._row_sizes_for: tuple[Hashable, int] | None = None
        self._row_sizes_font: QFont = QFont()
        self._est_metrics: tuple[str, int, int] | None = None
        self._unmeasured: set[int] = set()
        self._measure_timer = single_shot_timer(self._measure_slice)
        self._suspend_release_timer = single_shot_timer(self.release_documents, self.SUSPEND_RELEASE_MS)
        self._arrivals_moved_rows = False
        self._dirty_visible_rows: set[int] = set()
        app = QGuiApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._application_state_changed)
        self.processes = processes
        """The app's render processes: the only place a row's blocks become rich text."""
        self.pictures = pictures
        """The app's drawn rows (`RowPictures`), shared by every history it has open."""
        # Each drawn row's last prepared look (`styled_formatting`), by `row_identity`.
        self.last_shown: dict = {}
        self.app_renderer = renderer
        """The app's renderer, which follows `ui.theme` and the `diff` settings."""
        self.renderer = renderer
        """Replaced, never mutated, when the link context settles or the app's renderer
        restyles: a preparation already on the pool keeps the binding it was handed."""
        self.links_revision = 0
        self._colour_cache: tuple[ColourScheme, str, QColor, QColor] | None = None
        self._font_metrics_cache: dict[str, tuple[float, int, QFontMetricsF]] = {}
        self._font_spec_cache: tuple[QFont, str, float] | None = None
        self._backing_format_cache: tuple[int, int, QImage.Format] | None = None
        self._pin_threshold_cache: dict[object, float] = {}
        self._frame_paint: tuple[QWidget | None, QFont, float, QImage.Format, str, QColor, QColor, int] | None = None
        self._frame_painter: QPainter | None = None
        self._frame_unscaled = False
        self._frame_source_mode = False
        self._frame_dirty: tuple[DirectPaintClip, QRect | None, QRegion | None] = (
            ABSENT_DIRECT_PAINT_CLIP, None, None,
        )
        self._tile_paint_context = QAbstractTextDocumentLayout.PaintContext()

    def _font_measurement(self, font: QFont) -> tuple[float, int, QFontMetricsF]:
        """Cached ``(cell_width, lineSpacing, QFontMetricsF)`` for ``font``. Uses
        `horizontalAdvance("0")` rather than `averageCharWidth()` so monospace faces
        measure their actual glyph cell instead of an inflated OS/2 average."""
        font_key = font.key()
        if font_key in self._font_metrics_cache:
            return self._font_metrics_cache[font_key]
        metrics = QFontMetricsF(font)
        cell = max(1.0, metrics.horizontalAdvance("0") or metrics.averageCharWidth())
        line = QFontMetrics(font).lineSpacing() or 1
        result = (cell, line, metrics)
        self._font_metrics_cache = {font_key: result}
        return result

    def _font_metrics(self, font: QFont) -> tuple[float, int]:
        """Cached ``(cell_width, lineSpacing)`` for ``font``, avoiding per-row and
        per-scroll-frame `QFontMetrics` / `QFontMetricsF` allocations."""
        cell, line, _metrics = self._font_measurement(font)
        return cell, line

    def renderer_at_width(self, font: QFont, width: int) -> QtLineRenderer:
        """Every Qt preparation fits summaries with the displayed font's pixel advances."""
        cell, _line, metrics = self._font_measurement(font)
        room = max(1.0, width - 8.0)
        return self.renderer.at_width(
            max(1, int(room / cell)),
            summary_fit=MeasuredSummaryFit(room, metrics.horizontalAdvance),
        )

    def _theme_colours(self) -> tuple[str, QColor, QColor]:
        scheme = self.renderer.scheme
        cached = self._colour_cache
        if cached is not None and cached[0] is scheme:
            return cached[1], cached[2], cached[3]
        bg_hex = BackgroundColour.rgb(scheme).hex
        bg_color = QColor(bg_hex)
        fg_color = QColor(ForegroundColour.rgb(scheme).hex)
        self._colour_cache = (scheme, bg_hex, bg_color, fg_color)
        return bg_hex, bg_color, fg_color

    def background_qcolor(self) -> QColor:
        return self._theme_colours()[1]

    def link(self, links: LinkContext) -> bool:
        """Rows draw with these names from now on; rows prepared before are stale.
        Returns True when `links` actually changed so a parallel `acquire_links` with
        unchanged links never wipes prepared rows and flashes an already-loaded view."""
        if links == self.renderer.links:
            return False
        self.renderer = self.app_renderer.with_links(links)
        self.links_revision += 1
        self._pin_threshold_cache.clear()
        # Every row's key names the links it was drawn with: none keeps its height.
        self.forget_row_sizes()
        return True

    def restyle(self) -> None:
        """The app's renderer took a new scheme or diff marks: rows draw by it from now on,
        with the names they had; rows prepared before are stale."""
        self.renderer = self.app_renderer.with_links(self.renderer.links)
        self.links_revision += 1
        self._pin_threshold_cache.clear()
        self.forget_row_sizes()

    def row_key(self, fragment: HistoryFragment):
        return fragment.key

    def row_text(self, fragment: HistoryFragment) -> str:
        return fragment.row_text

    def row_preparer(self) -> AskedRowPreparer:
        """History rows are prepared in the app's render processes and nowhere else: Python
        on a thread of this process takes turns with the frame for the interpreter."""
        return AskedRowPreparer(self, PresentationBudget.batch_items)

    # HoldsRows: a unit is a row's key and its preparation.

    async def render_rows(self, waiting):
        """The one place a history row is sent to be rendered."""
        return await self.processes.submit(
            QtHistoryRowBatchRenderTask(tuple(preparation for _key, preparation in waiting)))

    def hold_row(self, waiting, row: RenderedRow) -> None:
        """The row takes its place in the cache, drawn or not yet, and is what the row lays
        out from now on (`_row_prepared`)."""
        key, _preparation = waiting
        self._row_prepared(key, row)

    def fragment_key(self, fragment: HistoryFragment, font: QFont, width: int):
        """A fragment's row as shown, with these links, in this font at this width: dividers
        fill the width. A draft or live row grows, so its revision is part of the key."""
        return self.drawn_key((fragment.key, fragment.shown, fragment.revision), font, width)

    def header_key(self, header: LineBlock, font: QFont, width: int):
        """A standalone block (pinned header or gap) on its own: prepared, kept and laid out as a row is."""
        return self.drawn_key(self.header_shown(header), font, width)

    @staticmethod
    def header_shown(header: LineBlock) -> tuple:
        """A standalone block's place in a key, where a row's has its fragment, look and revision:
        it is always drawn open, with a fixed `read_at` so cache lookups match stored entries."""
        return header, _STANDALONE_SHOWN, 0

    def _font_spec(self, font: QFont) -> tuple[str, float]:
        cached = self._font_spec_cache
        if cached is not None and cached[0] == font:
            return cached[1], cached[2]
        family = font.family()
        size = round(font.pointSizeF(), 2)
        self._font_spec_cache = (QFont(font), family, size)
        return family, size

    def drawn_key(self, shown: tuple, font: QFont, width: int):
        family, size = self._font_spec(font)
        return shown, self.links_revision, family, size, width

    def row_preparation(self, fragment: HistoryFragment, font: QFont, width: int) -> QtRowPreparation:
        """Data-only row work: Qt measures its monospace cell once; the worker owns HTML, of
        the row, of each leading block the pin measures on its own (the header blocks and the
        one after them) and of the header the row pins."""
        trailing = 0 if fragment.shown.collapsed else len(fragment.trailing(fragment.shown))
        return self.block_preparation(
            fragment.line_blocks, font, width,
            headed=fragment.header_blocks + 1, pinned=fragment.pinned_dividers,
            trailing=trailing,
        )

    def block_preparation(self, blocks, font: QFont, width: int, *, headed: int = 0,
                          pinned: tuple[Divider, ...] = (), trailing: int = 0) -> QtRowPreparation:
        bound = self.renderer_at_width(font, width)
        return QtRowPreparation(
            blocks=blocks,
            scheme=self.renderer.scheme,
            links=self.renderer.links,
            diff=self.renderer.diff,
            width=bound.width,
            summary_fit=bound.summary_fit.prepared(blocks, bound.width),
            headed=headed,
            pinned=pinned,
            trailing=trailing,
        )

    def _on_document_discarded(self, document: QtSurfaceDocument) -> None:
        document.retire_surfaces()
        self.pictures.drop_document(document)

    def _on_document_changed(
        self, document: QtSurfaceDocument, rect: QRectF, geometry_changed: bool,
    ) -> None:
        first = max(0, floor(rect.top() / self.TILE))
        if geometry_changed:
            self.pictures.drop_document_tiles_from(document, first)
        else:
            self.pictures.drop_document_tiles(document, first, ceil(rect.bottom() / self.TILE))

    def has_prepared_look(self, key) -> bool:
        return self.last_shown.get(self.row_identity(key)) in self._prepared

    def estimated_size(self, fragment: HistoryFragment, font: QFont, width: int) -> QSize:
        """Estimate row height using the cached monospace glyph advance (`horizontalAdvance('0')`)
        and accounting for message header, status footer, and paragraph spacing so unmeasured rows
        on newly prepended pages stay close to their laid-out height."""
        cell, line_h = self._font_metrics(font)
        if not fragment.has_blocks:
            return QSize(width, 0)
        if fragment.shown.collapsed:
            lines = 3 if fragment.message_header else 1
            return QSize(width, lines * line_h + self.ROW_PADDING)
        cols = max(1, int(max(1.0, width - 8.0) / cell))
        text = self.row_text(fragment)
        if text:
            raw_lines = text.split("\n")
            wrapped = sum(max(1, (len(line) + cols - 1) // cols) for line in raw_lines)
            para_gaps = sum(1 for line in raw_lines if not line.strip())
        else:
            wrapped = 1
            para_gaps = 0
        extra_lines = (2 if fragment.part_position.index == 0 and fragment.message_header else 0) + (
            1 if fragment.has_details else 0
        )
        return QSize(width, (wrapped + extra_lines) * line_h + para_gaps * 4 + self.ROW_PADDING)

    def prepared_look(self, key) -> RenderedRow | None:
        """The row's prepared formatting under `key`, or the look it last showed while a new
        one is prepared; none for a row that never had one."""
        return self._prepared.get(key) or self._prepared.get(self.last_shown.get(self.row_identity(key)))

    PREFORMATTED_SHEET = (
        f"pre {{ white-space: {PREFORMATTED.css_white_space}; margin-top: 0px; margin-bottom: 4px; }} "
        "p, blockquote, ul, ol, h1, h2, h3, h4, h5, h6 { margin-top: 0px; margin-bottom: 4px; }"
    )
    """Every `pre` in a row, whoever wrote it (a highlighted fence, Markdown's own for an
    unknown language, a tool's output), is laid out as the shared declaration says, and
    block elements suppress Qt's default 12-18 px top margin so text begins directly under
    its header divider."""

    def empty_document(self) -> QtSurfaceDocument:
        return self.view.surface_document(self.renderer)

    def new_document(self, font: QFont, width: int) -> QtSurfaceDocument:
        document = self.empty_document()
        document.setUndoRedoEnabled(False)
        document.setDocumentMargin(0)
        document.setDefaultFont(font)
        document.setTextWidth(self.text_width(width))
        document.setDefaultStyleSheet(self.PREFORMATTED_SHEET)
        return document

    def layout_width(self, extent: int) -> int:
        """The width a row is laid out and prepared at: the viewport's, whatever the row's
        own extent came out as (a row with an unwrapped block is wider). `extent` only
        before the view has a viewport."""
        return self.view.viewport_width() or extent

    def hinted_width(self, key, layout_width: int) -> int:
        """Horizontal extent for `key` at `layout_width`: `layout_width` while code wraps
        (preventing 1 px header-table rounding from creating phantom horizontal scroll range),
        and the document's measured extent when wrapping is off."""
        return self.renderer.diff.wrap.fitted_width(layout_width, self.row_extent(key, layout_width))

    def fragment_height(self, fragment: HistoryFragment, font: QFont, width: int) -> int:
        """How tall a fragment's row is at this width, before the model holds it. The shared
        row measurement caches this by key and width, so a pager summing its rows' pixels
        every scrolled frame lays each row out once, not afresh on every frame."""
        if not fragment.has_blocks:
            return 0
        key = self.fragment_key(fragment, font, width)
        formatting = PreparedOnFill(lambda: self.styled_formatting(key, fragment, font, width))
        return self.measured_height(key, font, width, formatting)

    def estimated_fragment_height(self, fragment: HistoryFragment, font: QFont, width: int) -> int:
        """Exact cached pixel height when already laid out, else O(1) character-wrap estimate."""
        if not fragment.has_blocks or width <= 0:
            return 0
        key = self.fragment_key(fragment, font, width)
        size = self.measured_size_for(key, width)
        if size is not None:
            return size.height()
        return self.estimated_size(fragment, font, width).height()

    def final_document_for(self, fragment: HistoryFragment, font: QFont, width: int) -> QTextDocument | None:
        """Laid-out document for `fragment` at `width`. While a new look of a previously drawn
        row is still being prepared on the worker, returns the previous look's document cached
        under its own key so the new key's document and height caches are never polluted."""
        key = self.fragment_key(fragment, font, width)
        cache_key = (key, width)
        document = self._documents.get(cache_key)
        if document is not None:
            self._documents.move_to_end(cache_key)
            return document
        if key in self._prepared:
            self._prepared.move_to_end(key)
            return self.laid_out(key, font, width, self._prepared[key])
        if key in self._pending:
            shown = self.last_shown.get(self.row_identity(key))
            if shown in self._prepared:
                return self.laid_out(shown, font, width, self._prepared[shown])
            return None
        if self.ensure_inline_prepared(fragment, font, width, key=key):
            return self.laid_out(key, font, width, self._prepared[key])
        formatting = self.keyed_formatting(key, fragment.row_text, self.row_preparation(fragment, font, width))
        if formatting.final:
            return self.laid_out(key, font, width, formatting)
        shown = self.last_shown.get(self.row_identity(key))
        if shown in self._prepared:
            return self.laid_out(shown, font, width, self._prepared[shown])
        return None

    def block_row(self, fragment: HistoryFragment, font: QFont, width: int, y: int) -> tuple[int, int]:
        """Which of `fragment`'s line blocks its row draws at pixel `y`, and which line of that
        block: the unit the fragment's own header decision (`sticky_header`) reads. A block's
        height is its own rows laid out at this width, cached as the row's height is. Only the
        header blocks are measured: past them the pin is the same in every block
        (`header_blocks`), so a `y` below them answers the first block after them."""
        blocks = fragment.line_blocks
        if not blocks:
            return 0, 0
        _cell, line = self._font_metrics(font)
        if y < line:
            return 0, 0
        decided = fragment.header_blocks
        if decided == 0 and len(blocks) > 1:
            return 0, 0
        key = self.fragment_key(fragment, font, width)
        prepared = self.prepared_look(key)
        if prepared is None:
            return 0, 0
        top: float = 0.0
        for index, html in enumerate(prepared.leading):
            if index == decided and index < len(blocks) - 1:
                return index, 0
            height = self._leading_block_height(blocks, key, index, html, font, width)
            if y < top + height or index == len(blocks) - 1:
                return index, max(0, int((y - top) // line))
            top += height
        return 0, 0

    def _leading_block_height(
        self, blocks, key, index: int, html: str, font: QFont, width: int
    ) -> float:
        block_key = blocks[index].standalone_cache_key(
            key, index, lambda header: self.header_key(header, font, width)
        )
        return self.measured_height(block_key, font, width, HtmlRow(html))

    def header_pin_threshold(self, fragment: HistoryFragment, font: QFont, width: int) -> float | None:
        """Minimum pixel offset `y` inside `fragment` at which its sticky header pins:
        the exact first pixel where the in-flow `Divider` crosses above the viewport's top edge
        (0 px for continuation fragments whose header is in an earlier row, 1 px when block 0 is
        the divider itself, and `leading_gap_height + 1` when a `Gap` precedes the divider).
        This eliminates the 1-line clipped dead zone and jump that waiting for `top + line` caused."""
        decided = fragment.header_blocks
        if decided <= 0:
            return 0.0
        if decided == 1:
            return 1.0
        key = self.fragment_key(fragment, font, width)
        cached = self._pin_threshold_cache.get(key)
        if cached is not None:
            return cached
        prepared = self.prepared_look(key)
        if prepared is None:
            return None
        blocks = fragment.line_blocks
        top = sum(
            self._leading_block_height(blocks, key, index, prepared.leading[index], font, width)
            for index in range(min(decided - 1, len(prepared.leading)))
        )
        threshold = top + 1.0
        if len(self._pin_threshold_cache) > self.MAX_PREPARED_ROWS:
            self._pin_threshold_cache.clear()
        self._pin_threshold_cache[key] = threshold
        return threshold

    def header_document(self, header: Divider, font: QFont, width: int) -> QTextDocument | None:
        """A pinned header laid out as its row lays it out at this width. Reuses the same
        cache key as `block_row` so crossing a message during scroll lays its header out once,
        and prepares the lightweight `Divider` inline on the warm renderer if its cache entry
        is cold (e.g. immediately after resize or theme switch)."""
        key = self.header_key(header, font, width)
        cache_key = (key, width)
        document = self._documents.get(cache_key)
        if document is not None:
            self._documents.move_to_end(cache_key)
            return document
        prepared = self._prepared.get(key)
        if prepared is None and width > 0:
            cell, _line = self._font_metrics(font)
            cols = max(1, int((width - 8) / cell))
            html = header.inline_html(self.renderer.at_width(cols))
            self._store_standalone_prepared(key, RenderedRow(html, (), ()))
            prepared = self._prepared.get(key)
        if prepared is not None:
            self._prepared.move_to_end(key)
            return self.laid_out(key, font, width, prepared)
        formatting = self.keyed_formatting(key, "", self.block_preparation((header,), font, width))
        return self.laid_out(key, font, width, formatting) if formatting.final else None

    def styled_formatting(self, key, fragment: HistoryFragment, font: QFont, width: int) -> RowFormatting:
        """The row's formatting under `key`; while a new look of a drawn row is still being
        prepared, the look it last showed. Fast-paths cached rows before computing
        `clipboard_text` or `QFontMetricsF` on every scroll paint."""
        if key in self._prepared:
            self._prepared.move_to_end(key)
            return self._prepared[key]
        if self.ensure_inline_prepared(fragment, font, width, key=key):
            return self._prepared[key]
        formatting = self.keyed_formatting(key, fragment.row_text, self.row_preparation(fragment, font, width))
        if not formatting.final:
            shown = self.last_shown.get(self.row_identity(key))
            if shown in self._prepared:
                return self._prepared[shown]
        return formatting

    @staticmethod
    def row_identity(key):
        """Which drawn row a preparation key is for, across widths and looks: the fragment,
        collapsed state, links, and font. Keeping width out of identity lets width changes
        recompose non-diff rows inline and keeps diff rows showing rich text while resizing."""
        (fragment_key, shown, _revision), links_revision, family, size, _width = key
        return fragment_key, shown.collapsed, links_revision, family, size

    def _store_standalone_prepared(self, key, prepared: RenderedRow) -> None:
        self._pending.discard(key)
        self._prepared[key] = prepared
        self._prepared.move_to_end(key)
        if len(self._prepared) > self.MAX_PREPARED_ROWS:
            evicted, _ = self._prepared.popitem(last=False)
            self._drop_key_metrics(evicted)

    def _record_shown_row(self, key, rendered: RenderedRow) -> None:
        self.last_shown[self.row_identity(key)] = key
        _shown, *look = key
        for header, html in rendered.pinned:
            alone = self.header_shown(header), *look
            if alone not in self._prepared:
                self._store_standalone_prepared(alone, RenderedRow(html, (), ()))

    def _prune_last_shown(self) -> None:
        if len(self.last_shown) > 2 * self.MAX_PREPARED_ROWS:
            self.last_shown = {row: shown for row, shown in self.last_shown.items() if shown in self._prepared}

    def _store_inline_prepared(self, key, rendered: RenderedRow) -> None:
        """Record an inline-prepared or width-recomposed row directly without invalidating
        active row sizes or arming a redundant `_viewport_update_timer` mid-layout."""
        self._store_standalone_prepared(key, rendered)
        self._record_shown_row(key, rendered)
        self._prune_last_shown()

    def _row_prepared(self, key, prepared: RenderedRow) -> None:
        if self._stopped:
            return
        awaited = key in self._pending
        self._pending.discard(key)
        self._prepared[key] = prepared
        if len(self._prepared) > self.MAX_PREPARED_ROWS:
            evicted, _ = self._prepared.popitem(last=False)
            self._drop_key_metrics(evicted)
        self._drop_key_metrics(key)
        had_kept = key in self._row_size_keys
        moved = self._moves_rows(key, awaited)
        if moved:
            self._arrivals_moved_rows = True
        if any((moved, awaited, had_kept)):
            if self._scroll_paused:
                self._deferred_viewport_update = True
            elif not self._viewport_update_timer.isActive():
                self._viewport_update_timer.start()
        if key in self._prepared:
            self._record_shown_row(key, prepared)
        self._prune_last_shown()

    def is_prepared(self, key) -> bool:
        return key in self._prepared

    def ensure_inline_prepared(
        self, fragment: HistoryFragment, font: QFont, width: int, *, key=None,
    ) -> bool:
        """Satisfy `key` in-process either by width-recomposing an already-prepared row
        (zero Markdown/Pygments/worker work) or by rendering an all-inline row directly."""
        return (
            self.recompose_for_width(fragment, font, width, key=key)
            or self.prepare_inline(fragment, font, width, key=key)
        )

    def _can_prepare_inline(self, fragment: HistoryFragment, width: int) -> bool:
        if self._stopped or width <= 0:
            return False
        return fragment.has_blocks

    def recompose_for_width(
        self, fragment: HistoryFragment, font: QFont, width: int, *, key=None,
    ) -> bool:
        """Recompose an already-prepared row at a new `width` in-process by reusing
        width-independent block HTML (Markdown, code, text) and re-rendering only
        width-sensitive inline blocks (`Divider`, `Summary`)."""
        if not self._can_prepare_inline(fragment, width):
            return False
        key = self.fragment_key(fragment, font, width) if key is None else key
        if key in self._prepared:
            return True
        prev_key = self.last_shown.get(self.row_identity(key))
        if prev_key is None or prev_key[:-1] != key[:-1]:
            return False
        prev = self._prepared.get(prev_key)
        if prev is None or not prev.blocks_html:
            return False
        blocks = tuple(fragment.line_blocks)
        if not blocks:
            return False
        trailing = 0 if fragment.shown.collapsed else len(fragment.trailing(fragment.shown))
        recomposed = prev.recompose_for_width(
            blocks,
            self.renderer_at_width(font, width),
            headed=fragment.header_blocks + 1,
            pinned=fragment.pinned_dividers,
            trailing=trailing,
        )
        if recomposed is None:
            return False
        self._store_inline_prepared(key, recomposed)
        return True

    def prepare_inline(
        self, fragment: HistoryFragment, font: QFont, width: int, *, key=None,
    ) -> bool:
        """Prepare a lightweight non-Markdown row (e.g. a collapsed message's header +
        1-line summary or collapsed tool call) immediately using the already-warm
        `self.renderer` so it lays out in one frame (< 1 ms) without a RenderProcessPool
        round-trip."""
        if not self._can_prepare_inline(fragment, width):
            return False
        blocks = tuple(fragment.line_blocks)
        if not blocks or not all(block.can_render_inline for block in blocks):
            return False
        key = self.fragment_key(fragment, font, width) if key is None else key
        if key in self._prepared:
            return True
        inline_renderer = self.renderer_at_width(font, width)
        rendered_blocks = self._render_inline_blocks(blocks, inline_renderer)
        if rendered_blocks is None:
            return False
        trailing = 0 if fragment.shown.collapsed else len(fragment.trailing(fragment.shown))
        rendered = RenderedRow.from_blocks(
            blocks,
            rendered_blocks,
            lambda header: header.inline_html(inline_renderer),
            headed=fragment.header_blocks + 1,
            pinned=fragment.pinned_dividers,
            trailing=trailing,
        ).with_surfaces(fragment.surfaces)
        self._store_inline_prepared(key, rendered)
        return True

    @staticmethod
    def _render_inline_blocks(blocks, inline_renderer) -> tuple[str, ...] | None:
        parts: list[str] = []
        for block in blocks:
            block_html = block.inline_html(inline_renderer)
            if block_html is None:
                return None
            parts.append(block_html)
        return tuple(parts)

    def prepare_status_update(
        self, fragment: HistoryFragment, previous_shown: Shown, font: QFont, width: int, row: int,
    ) -> bool:
        """Update a height-preserving notification status inline by reusing the cached body HTML
        (`prefix_html`) and rendering only the 1-line clipped `Summary` block — zero worker
        round-trip, zero re-layout, and immediate eviction of superseded `Checking` tiles."""
        if not self._can_prepare_inline(fragment, width):
            return False
        old_key = self.drawn_key((fragment.key, previous_shown, fragment.revision), font, width)
        new_key = self.fragment_key(fragment, font, width)
        if old_key == new_key:
            return True
        old_rendered = self._prepared.get(old_key)
        if old_rendered is None:
            return False
        trailing_blocks = fragment.trailing(fragment.shown)
        if not trailing_blocks:
            return False
        trailing_parts = self._render_inline_blocks(trailing_blocks, self.renderer_at_width(font, width))
        if trailing_parts is None:
            return False
        trailing_html = "".join(trailing_parts)
        new_rendered = old_rendered.with_status_tail(trailing_parts)
        self._pending.discard(new_key)
        self._prepared.pop(old_key, None)
        self._prepared[new_key] = new_rendered
        self.last_shown[self.row_identity(new_key)] = new_key
        old_widths = self._metrics.pop(old_key, None)
        if old_widths is not None:
            for cached_w in old_widths:
                old_doc = self._documents.pop((old_key, cached_w), None)
                if old_doc is not None:
                    self._rekey_status_document(old_doc, new_key, cached_w, trailing_html, len(trailing_blocks))
            self._metrics[new_key] = old_widths
        else:
            old_doc = self._documents.pop((old_key, width), None)
            if old_doc is not None:
                self._rekey_status_document(old_doc, new_key, width, trailing_html, len(trailing_blocks))
        if old_key in self._pin_threshold_cache:
            self._pin_threshold_cache[new_key] = self._pin_threshold_cache.pop(old_key)
        if 0 <= row < len(self._row_sizes):
            kept = self._row_sizes[row]
            if kept is not None and kept.key == old_key:
                bucket = self._row_size_keys.get(old_key)
                if bucket is not None:
                    remaining = [item for item in bucket if item is not kept]
                    if remaining:
                        self._row_size_keys[old_key] = remaining
                    else:
                        del self._row_size_keys[old_key]
                kept.key = new_key
                self._row_size_keys.setdefault(new_key, []).append(kept)
        return True

    def _rekey_status_document(
        self, document: QtSurfaceDocument, new_key, width: int, trailing_html: str, trailing_count: int,
    ) -> None:
        """Patch a single-line trailing `Summary` block in place on `document` (~0.15 ms) so
        scrolling onto the row never re-runs full `QTextDocument.setHtml` inside `paintEvent`,
        and evict only the bottom tile(s) overlapping that status block."""
        if trailing_count == 1 and document.blockCount() >= 1:
            block = document.lastBlock()
            block_top = int(document.documentLayout().blockBoundingRect(block).top())
            cursor = QTextCursor(block)
            cursor.movePosition(QTextCursor.MoveOperation.StartOfBlock)
            cursor.movePosition(QTextCursor.MoveOperation.EndOfBlock, QTextCursor.MoveMode.KeepAnchor)
            cursor.removeSelectedText()
            cursor.insertHtml(trailing_html)
            self.store_document(new_key, width, document)
            self.pictures.drop_document_tiles_from(document, max(0, block_top // self.TILE))
            return
        self._on_document_discarded(document)

    TILE = 256
    """Pixels of a row's height one picture holds. A row is as tall as its message, and a
    long message's whole picture would take most of what the app may retain; in 256px tiles
    (3.3 MB at 3x DPR instead of 13.2 MB at 1024px), the cache holds ~19 tiles across rows
    instead of 4 and each tile rasterizes only its own clipped band."""

    TILE_X = 512
    """Pixels of a row's width one picture holds. Normal portrait rows fit in one column
    (zero extra tiles); wide unwrapped code/diff rows rasterize only visible columns instead
    of allocating multi-megabyte full-width slabs."""

    def release_documents(self) -> None:
        """Drop this delegate's laid-out documents (and their tiles in the shared
        `RowPictures` via `_on_document_discarded`) without wiping other open tabs' tiles."""
        for document in self._documents.values():
            self._on_document_discarded(document)
        self._documents.clear()
        self._backing_format_cache = None
        self._pin_threshold_cache.clear()

    def _paint_tile_document(
        self, drawing: QPainter, palette: QPalette, document: QtSurfaceDocument,
        left: int, top: int, width: int, height: int,
    ) -> None:
        """Draw only the `[left, left + width] x [top, top + height]` tile of `document`
        into a tile `QImage`. Setting `context.clip` skips off-tile blocks inside Qt's layout."""
        drawing.save()
        drawing.translate(-left, -top)
        clip = QRectF(left, top, width, height)
        drawing.setClipRect(clip)
        context = self._tile_paint_context
        context.palette = palette
        context.clip = clip
        document.documentLayout().draw(drawing, context)
        if left < 3:
            document.paint_accent_bars(drawing, clip)
        drawing.restore()

    def _rasterize_tile(
        self,
        document: QtSurfaceDocument,
        palette: QPalette,
        left: int,
        top: int,
        width: int,
        height: int,
        ratio: float,
        img_format: QImage.Format,
        bg_color: QColor,
    ) -> QImage:
        """Rasterize one `(left, top, width, height)` tile of `document` into a 1:1 physical-pixel
        backing-store-matched `QImage`."""
        picture = self.pictures.acquire(
            max(1, ceil(width * ratio)),
            max(1, ceil(height * ratio)),
            img_format,
        )
        picture.fill(bg_color)
        drawing = QPainter(picture)
        if ratio != 1.0:
            drawing.scale(ratio, ratio)
        self._paint_tile_document(drawing, palette, document, left, top, width, height)
        drawing.end()
        return picture

    def prewarm_row_tiles(
        self,
        fragment: HistoryFragment,
        font: QFont,
        width: int,
        row_h: int,
        ratio: float,
        img_format: QImage.Format,
        bg_hex: str,
        bg_color: QColor,
        palette: QPalette,
        *,
        from_bottom: bool,
        deadline: float,
        allow_layout: bool = True,
        max_tiles: int = 0,
    ) -> bool:
        """Pre-rasterize cached `QImage` tiles for one prepared off-screen row until `deadline`
        or `max_tiles` (when > 0). With `allow_layout=False`, only already-laid-out documents in
        `self._documents` are rasterized so active scrolling never runs `QTextDocument.setHtml`
        synchronously inside `paintEvent`."""
        if not fragment.has_blocks or row_h <= 0:
            return True
        if monotonic() >= deadline:
            return False
        key = self.fragment_key(fragment, font, width)
        if allow_layout:
            document = self.final_document_for(fragment, font, width)
        else:
            cache_key = (key, width)
            document = self._documents.get(cache_key)
            if document is not None:
                self._documents.move_to_end(cache_key)
        if document is None:
            return True
        rect_w = max(width, self.hinted_width(key, width))
        look = (rect_w, row_h, ratio, bg_hex, img_format)
        row_id = id(document)
        tile_h = self.TILE
        tile_w = self.TILE_X
        y_count = (row_h + tile_h - 1) // tile_h
        x_count = (rect_w + tile_w - 1) // tile_w
        y_indices = range(y_count - 1, -1, -1) if from_bottom else range(y_count)
        pictures_kept = self.pictures.kept
        rasterized = 0
        for tile_y in y_indices:
            top = tile_y * tile_h
            height = min(tile_h, row_h - top)
            for tile_x in range(x_count):
                left = tile_x * tile_w
                w = min(tile_w, rect_w - left)
                tile_key = (row_id, tile_y, tile_x)
                if pictures_kept(tile_key, look, document) is not None:
                    continue
                if monotonic() >= deadline:
                    return False
                picture = self._rasterize_tile(
                    document, palette, left, top, w, height, ratio, img_format, bg_color,
                )
                self.pictures.keep(tile_key, look, document, picture)
                rasterized += 1
                if max_tiles > 0 and rasterized >= max_tiles:
                    return False
        return True

    def _paint_document_direct(
        self,
        painter: QPainter,
        document: QtSurfaceDocument,
        rect: QRect,
        clip_region: DirectPaintClip,
        arrival: ViewportArrivalState,
        highlight: TapHighlight,
    ) -> None:
        """Paint `document` directly into `painter` through `highlight.paint_document`,
        bypassing cached tiles so tile caches stay untouched."""
        shown = clip_region.shown_rect(rect)
        if shown.isEmpty():
            return
        _bg_hex, bg_color, fg_color = self._theme_colours()
        device = self.view.backing_device()
        palette = device.palette() if device is not None else QPalette()
        painter.save()
        if self._frame_unscaled and self._frame_paint is not None:
            ratio = self._frame_paint[2]
            painter.scale(ratio, ratio)
        if self._frame_source_mode:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
        if arrival.active:
            painter.setOpacity(arrival.opacity)
        else:
            painter.fillRect(shown, bg_color)
        painter.translate(rect.topLeft())
        local_clip = QRectF(
            shown.left() - rect.left(),
            shown.top() - rect.top(),
            shown.width(),
            shown.height(),
        )
        painter.setClipRect(local_clip)
        highlight.paint_document(painter, document, palette, bg_color, fg_color, local_clip)
        if local_clip.left() < 3.0:
            document.paint_accent_bars(painter, local_clip)
        painter.restore()

    def _resolve_frame_paint(
        self, painter: QPainter, viewport_width: int = 0,
    ) -> tuple[QWidget | None, QFont, float, QImage.Format, str, QColor, QColor, int]:
        device = self.view.backing_device()
        font = device.font() if device is not None else QFont()
        paint_device = painter.device()
        ratio = paint_device.devicePixelRatioF()
        cached_fmt = self._backing_format_cache
        dev_id = id(paint_device)
        wid_id = id(device)
        if cached_fmt is not None and cached_fmt[0] == dev_id and cached_fmt[1] == wid_id:
            img_format = cached_fmt[2]
        else:
            img_format = (
                resolve_backing_format(device, painter)
                if device is not None
                else painter_backing_format(painter)
            )
            self._backing_format_cache = (dev_id, wid_id, img_format)
        bg_hex, bg_color, fg_color = self._theme_colours()
        layout_w = self.layout_width(viewport_width) if viewport_width else 0
        return device, font, ratio, img_format, bg_hex, bg_color, fg_color, layout_w

    def begin_paint(
        self,
        painter: QPainter,
        viewport_rect: QRect,
        *,
        animating: bool = False,
        dirty: DirectPaintClip = ABSENT_DIRECT_PAINT_CLIP,
    ) -> None:
        frame = self._resolve_frame_paint(painter, viewport_rect.width())
        self._frame_paint = frame
        self._frame_painter = painter
        ratio = frame[2]
        self.pictures.adapt_pixel_ratio(ratio)
        # Keep `CompositionMode_Source` as the frame fast path even when an arrival animation is
        # running; only the arriving row itself temporarily switches to `SourceOver` + opacity.
        self._frame_source_mode = True
        dirty_rect, multi = dirty.frame_cache()
        self._frame_dirty = (dirty, dirty_rect, multi)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        if ratio != 1.0:
            # Cancel Qt's logical->physical device scale once per frame so every steady-state
            # row blits 1:1 physical tiles with zero per-row `painter.save/scale/restore`.
            painter.save()
            painter.scale(1.0 / ratio, 1.0 / ratio)
            self._frame_unscaled = True
        else:
            self._frame_unscaled = False

    def end_paint(self) -> None:
        if self._frame_unscaled and self._frame_painter is not None:
            self._frame_painter.restore()
        self._frame_unscaled = False
        self._frame_painter = None
        self._frame_paint = None
        self._frame_source_mode = False
        self._frame_dirty = (ABSENT_DIRECT_PAINT_CLIP, None, None)

    def paint_row(
        self, painter: QPainter, row: int, fragment: HistoryFragment, rect: QRect, clip_region: DirectPaintClip
    ) -> None:
        """Paint one history row from cached `QImage` tiles (or directly with inverted text
        and divider rules when this row carries the active `TapHighlight`), applying the
        viewport's unified `ViewportArrivalState` (synchronized upward slide + fade-in)."""
        if not fragment.has_blocks:
            return
        arrival = self.view.arrival_state(fragment.key, rect.height()) if self.view.has_active_arrivals else SETTLED_ARRIVAL
        paint_rect = rect.translated(0, round(arrival.offset_y)) if arrival.offset_y else rect
        # Clip an arriving non-final row to its own layout slot so its downward slide offset
        # never draws over the sibling row underneath it while the arrival animation is running.
        is_last = row + 1 >= self.view.model_rows.rowCount()
        clip_to_slot = bool(arrival.offset_y and not is_last)
        if arrival.active:
            frame = self._frame_paint
            bg_color = frame[5] if frame is not None else self.background_qcolor()
            clear_rect = rect if clip_to_slot else rect.united(paint_rect)
            if self._frame_unscaled and frame is not None:
                ratio = frame[2]
                px_l = floor(clear_rect.left() * ratio)
                px_t = floor(clear_rect.top() * ratio)
                px_r = ceil((clear_rect.right() + 1) * ratio)
                px_b = ceil((clear_rect.bottom() + 1) * ratio)
                painter.fillRect(QRect(px_l, px_t, max(0, px_r - px_l), max(0, px_b - px_t)), bg_color)
            else:
                painter.fillRect(clear_rect, bg_color)
        row_clip = clip_region.intersected_rect(rect) if clip_to_slot else clip_region
        highlight = self.view.tap_highlight
        if highlight.on_row(fragment):
            frame = self._frame_paint
            font = frame[1] if frame is not None else (
                self.view.backing_device().font() if self.view.backing_device() is not None else QFont()
            )
            document = self.final_document_for(fragment, font, self.layout_width(paint_rect.width()))
            if document is not None:
                self._paint_document_direct(painter, document, paint_rect, row_clip, arrival, highlight)
                self.view.tap_highlight_painted()
                self.view.row_painted(fragment, paint_rect)
                return
        self.paint_pictures(painter, fragment, paint_rect, row_clip, arrival, clip_to_shown=clip_to_slot)
        self.view.row_painted(fragment, paint_rect)

    def paint_pictures(
        self,
        painter: QPainter,
        fragment: HistoryFragment,
        rect: QRect,
        clip_region: DirectPaintClip,
        arrival: ViewportArrivalState = SETTLED_ARRIVAL,
        *,
        clip_to_shown: bool = False,
    ) -> bool:
        """The tiles of the row that this paint shows, each drawn once into a backing-store-matched
        `QImage` and blitted with `CompositionMode_Source` on subsequent frames (including plain
        placeholder tiles while a row is still preparing on the worker)."""
        frame = self._frame_paint
        if frame is None:
            frame = self._resolve_frame_paint(painter)
        device, font, ratio, img_format, bg_hex, bg_color, _fg_color, layout_w = frame
        palette: QPalette | None = None
        width = layout_w or self.layout_width(rect.width())
        document = self.final_document_for(fragment, font, width)
        frame_dirty, frame_dirty_rect, frame_multi = self._frame_dirty
        if clip_region is frame_dirty and frame_dirty_rect is not None and not painter.hasClipping():
            shown = frame_dirty_rect.intersected(rect)
            tile_clip = frame_multi
        else:
            effective_clip = (
                clip_region.intersected_region(painter.clipRegion())
                if painter.hasClipping() else clip_region
            )
            shown, tile_clip = effective_clip.shown_and_multi(rect)
        if shown.isEmpty():
            return True
        rect_left = rect.left()
        rect_top = rect.top()
        rect_w = rect.width()
        rect_h = rect.height()
        look = (rect_w, rect_h, ratio, bg_hex, img_format)
        row_id = (
            id(document)
            if document is not None
            else (id(self), self.fragment_key(fragment, font, width))
        )
        already_unscaled = self._frame_unscaled and painter is self._frame_painter
        needs_scale = ratio != 1.0 and not already_unscaled
        needs_state = arrival.active or clip_to_shown or not self._frame_source_mode or needs_scale
        if needs_state:
            painter.save()
            if clip_to_shown:
                if already_unscaled:
                    px_l = floor(shown.left() * ratio)
                    px_t = floor(shown.top() * ratio)
                    px_r = ceil((shown.right() + 1) * ratio)
                    px_b = ceil((shown.bottom() + 1) * ratio)
                    painter.setClipRect(QRect(px_l, px_t, max(0, px_r - px_l), max(0, px_b - px_t)))
                else:
                    painter.setClipRect(shown)
            if arrival.active:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
                painter.setOpacity(arrival.opacity)
            elif not self._frame_source_mode:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            if needs_scale:
                # Cancel Qt's logical->physical device scale so cached 1:1 physical tiles blit via
                # Qt's TxTranslate memcpy fast path instead of fractional-DPR bilinear resampling.
                painter.scale(1.0 / ratio, 1.0 / ratio)
        plain_doc: QTextDocument | None = None
        tile_h = self.TILE
        tile_w = self.TILE_X
        pictures_kept = self.pictures.kept
        shown_left = shown.left()
        shown_top = shown.top()
        shown_right = shown.right()
        shown_bottom = shown.bottom()
        if ratio != 1.0:
            clip_px_l = floor(shown_left * ratio)
            clip_px_t = floor(shown_top * ratio)
            clip_px_r = ceil((shown_right + 1) * ratio)
            clip_px_b = ceil((shown_bottom + 1) * ratio)
        y_start = (shown_top - rect_top) // tile_h
        y_end = (shown_bottom - rect_top) // tile_h
        x_start = (shown_left - rect_left) // tile_w
        x_end = (shown_right - rect_left) // tile_w
        for tile_y in range(y_start, y_end + 1):
            top = tile_y * tile_h
            height = min(tile_h, rect_h - top)
            draw_y = rect_top + top
            for tile_x in range(x_start, x_end + 1):
                left = tile_x * tile_w
                width = min(tile_w, rect_w - left)
                draw_x = rect_left + left
                if tile_clip is not None and not tile_clip.intersects(
                    QRect(draw_x, draw_y, width, height)
                ):
                    continue
                tile_key = (row_id, tile_y, tile_x)
                picture = pictures_kept(tile_key, look, document)
                if picture is None:
                    if palette is None:
                        palette = device.palette() if device is not None else QPalette()
                    if document is not None:
                        target_doc = document
                    else:
                        if plain_doc is None:
                            plain_doc = self.new_document(font, self.layout_width(rect_w))
                            plain_doc.setPlainText(self.row_text(fragment))
                        target_doc = plain_doc
                    picture = self._rasterize_tile(
                        target_doc, palette, left, top, width, height, ratio, img_format, bg_color,
                    )
                    self.pictures.keep(tile_key, look, document, picture)
                if ratio != 1.0:
                    px_x = floor(draw_x * ratio + 0.5)
                    px_y = floor(draw_y * ratio + 0.5)
                    px_w = max(1, floor((draw_x + width) * ratio + 0.5) - px_x)
                    px_h = max(1, floor((draw_y + height) * ratio + 0.5) - px_y)
                    vis_l = px_x if px_x >= clip_px_l else clip_px_l
                    vis_t = px_y if px_y >= clip_px_t else clip_px_t
                    px_r = px_x + px_w
                    px_b = px_y + px_h
                    vis_r = px_r if px_r <= clip_px_r else clip_px_r
                    vis_b = px_b if px_b <= clip_px_b else clip_px_b
                    if vis_r > vis_l and vis_b > vis_t:
                        painter.drawImage(
                            vis_l, vis_t, picture,
                            vis_l - px_x, vis_t - px_y, vis_r - vis_l, vis_b - vis_t,
                        )
                else:
                    vis_l = draw_x if draw_x >= shown_left else shown_left
                    vis_t = draw_y if draw_y >= shown_top else shown_top
                    end_x = draw_x + width - 1
                    end_y = draw_y + height - 1
                    vis_r = end_x if end_x <= shown_right else shown_right
                    vis_b = end_y if end_y <= shown_bottom else shown_bottom
                    if vis_r >= vis_l and vis_b >= vis_t:
                        painter.drawImage(
                            vis_l, vis_t, picture,
                            vis_l - draw_x, vis_t - draw_y,
                            vis_r - vis_l + 1, vis_b - vis_t + 1,
                        )
        if needs_state:
            painter.restore()
        return True

    MAX_PREPARED_ROWS = 10_000

    MAX_DOCUMENTS = 500

    ROW_PADDING = 0

    MEASURE_SLICE_SECONDS = 0.002

    SUSPEND_RELEASE_MS = 60_000

    def bind_view(self, view: VirtualRowCanvas) -> None:
        self.view = view
        self._viewport_update_timer.setParent(view)
        self._measure_timer.setParent(view)
        self._suspend_release_timer.setParent(view)

    def set_scroll_paused(self, paused: bool) -> None:
        """Pause background off-screen row measurement and layout invalidations during active
        finger drag or fling; flush deferred updates once motion settles."""
        if self._scroll_paused == paused:
            return
        self._scroll_paused = paused
        if paused:
            if self._viewport_update_timer.isActive():
                self._viewport_update_timer.stop()
                self._deferred_viewport_update = True
            return
        if self._deferred_viewport_update:
            self._deferred_viewport_update = False
            if not self._viewport_update_timer.isActive():
                self._viewport_update_timer.start()
        if self._unmeasured and not self._measure_timer.isActive():
            self._measure_timer.start()

    def text_width(self, width: int) -> float:
        return width

    def stop_preparation(self) -> None:
        pass

    @cached_property
    def preparer(self) -> RowPreparer:
        return self.row_preparer()

    def keyed_formatting(self, key: Hashable, text: str, prepare) -> RowFormatting:
        if key in self._prepared:
            self._prepared.move_to_end(key)
            return self._prepared[key]
        if self.preparing and key not in self._pending:
            self._pending.add(key)
            self.preparer.prepare(key, prepare)
        return PendingRow(text)

    def store_document(self, key: Hashable, width: int, document: QtSurfaceDocument) -> None:
        self._documents[(key, width)] = document
        document.observe_surface_changes(partial(self._surface_document_changed, key, width, document))

    def _surface_document_changed(
        self, key: Hashable, width: int, document: QtSurfaceDocument,
        rect: QRectF, geometry_changed: bool,
    ) -> None:
        self._on_document_changed(document, rect, geometry_changed)
        if not geometry_changed:
            self.view.rows_repainted(
                tuple(kept.row for kept in self._row_size_keys.get(key, ()))
            )
            return
        self._metrics[key][width].size = None
        moved = self._moves_rows(key, False)
        self._arrivals_moved_rows |= moved
        if self._scroll_paused:
            self._deferred_viewport_update = True
        elif not self._viewport_update_timer.isActive():
            self._viewport_update_timer.start()

    def refresh_surfaces(self) -> None:
        """The cached documents retain their readers while a view changes their bounds."""
        for document in tuple(self._documents.values()):
            document.refresh_surfaces()

    def _key_metrics(self, key: Hashable) -> dict[int, RowMetrics]:
        widths = self._metrics.get(key)
        if widths is not None:
            self._metrics.move_to_end(key)
            return widths
        widths = {}
        self._metrics[key] = widths
        if len(self._metrics) > self.MAX_PREPARED_ROWS:
            evicted, evicted_widths = self._metrics.popitem(last=False)
            for width in evicted_widths:
                old_doc = self._documents.pop((evicted, width), None)
                if old_doc is not None:
                    self._on_document_discarded(old_doc)
        return widths

    def _record_measured_size(self, key: Hashable, width: int, size: QSize) -> None:
        widths = self._key_metrics(key)
        entry = widths.get(width)
        if entry is None:
            widths[width] = RowMetrics(size=size)
        else:
            entry.size = size

    def _drop_key_metrics(self, key: Hashable) -> None:
        widths = self._metrics.pop(key, None)
        if widths is not None:
            for width in widths:
                old_doc = self._documents.pop((key, width), None)
                if old_doc is not None:
                    self._on_document_discarded(old_doc)

    def measured_size_for(self, key: Hashable, width: int) -> QSize | None:
        widths = self._metrics.get(key)
        if widths is None:
            return None
        entry = widths.get(width)
        return None if entry is None else entry.size

    def laid_out(
        self, key: Hashable, font: QFont, width: int, formatting: RowFormatting
    ) -> QtSurfaceDocument:
        cache_key = (key, width)
        document = self._documents.get(cache_key)
        if document is not None:
            self._documents.move_to_end(cache_key)
            return document
        document = self.new_document(font, width)
        formatting.fill(document)
        self.store_document(key, width, document)
        widths = self._key_metrics(key)
        entry = widths.get(width)
        if entry is None:
            entry = widths[width] = RowMetrics()
        # `document.size()` reports both intrinsic width and laid-out height in one pass;
        # recording both here prevents `measured_height()` from invoking `size()` a second time.
        doc_size = document.size()
        extent = math.ceil(doc_size.width())
        if extent > width:
            entry.extent = extent
        entry.record_initial_size(width, self, doc_size)
        if len(self._documents) > self.MAX_DOCUMENTS:
            _evicted_key, evicted_doc = self._documents.popitem(last=False)
            self._on_document_discarded(evicted_doc)
        return document

    def row_extent(self, key: Hashable, width: int) -> int:
        widths = self._metrics.get(key)
        if widths is None:
            return width
        entry = widths.get(width)
        return width if entry is None else entry.extent_or(width)

    def measured_height(self, key: Hashable, font: QFont, width: int, formatting: RowFormatting) -> int:
        size = self.measured_size_for(key, width)
        if size is not None:
            return size.height()
        formatting = formatting.resolved()
        if not formatting.final:
            return formatting.estimated_height(font, self.text_width(width)) + self.ROW_PADDING
        document = self.laid_out(key, font, width, formatting)
        size = self.measured_size_for(key, width)
        if size is None:
            size = QSize(width, math.ceil(document.size().height()) + self.ROW_PADDING)
            self._record_measured_size(key, width, size)
        return size.height()

    def _rows_prepared(self, batch: list[tuple[Hashable, RowFormatting]]) -> None:
        if self._stopped:
            return
        for key, prepared in batch:
            self._row_prepared(key, prepared)

    def _moves_rows(self, key: Hashable, awaited: bool) -> bool:
        """Invalidate row-slot height records without running synchronous `QTextDocument.setHtml`
        inside worker-completion batches; during active scroll, repaint a visible row in place only
        when its height is unchanged or it is replacing a plain-text placeholder."""
        kept_sizes = self._row_size_keys.pop(key, ())
        moves = awaited and not kept_sizes
        for kept in kept_sizes:
            size = kept.size
            if size is None:
                continue
            cached_size = self.measured_size_for(key, size.width())
            visible = self.view.row_is_visible(kept.row)
            height_changed = cached_size is None or cached_size.height() != size.height()
            if kept.estimated or height_changed:
                kept.size = None
                moves = True
                self.view.invalidate_row_height(kept.row)
                if visible:
                    self._dirty_visible_rows.add(kept.row)
                    if self._scroll_paused and not self.has_prepared_look(key):
                        self.view.update_row(kept.row)
            else:
                self._row_size_keys.setdefault(key, []).append(kept)
                if visible:
                    self._dirty_visible_rows.add(kept.row)
                    if self._scroll_paused:
                        self.view.update_row(kept.row)
        return moves

    def _update_viewport(self) -> None:
        if self._scroll_paused:
            self._deferred_viewport_update = True
            return
        moved, self._arrivals_moved_rows = self._arrivals_moved_rows, False
        dirty_visible = tuple(self._dirty_visible_rows)
        self._dirty_visible_rows.clear()
        if moved:
            self.view.rows_changed()
            for row in dirty_visible:
                self.view.update_row(row)
        elif dirty_visible:
            self.view.rows_repainted(dirty_visible)

    def _application_state_changed(self, announced: Qt.ApplicationState) -> None:
        """Defer dropping laid-out documents and tiles across brief Android app switches so
        reopening within `SUSPEND_RELEASE_MS` paints from warm caches without a 100+ ms
        re-layout/re-rasterize stall, while prolonged backgrounding still returns memory."""
        if self._stopped or not shiboken6.isValid(self._suspend_release_timer):
            return
        for state in settled_states(announced):
            if state is Qt.ApplicationState.ApplicationSuspended:
                if not self._suspend_release_timer.isActive():
                    self._suspend_release_timer.start()
            elif state is Qt.ApplicationState.ApplicationActive:
                self._suspend_release_timer.stop()

    def width_changed(self) -> None:
        """Invalidate active row-size vectors for a width or font change while keeping
        width-keyed `_documents` and `_metrics` LRUs warm across sidebar open/close toggles."""
        self.forget_row_sizes()

    def forget_row_sizes(self) -> None:
        self._row_sizes = []
        self._row_size_keys.clear()
        self._row_sizes_for = None
        self._unmeasured.clear()
        self._dirty_visible_rows.clear()

    def ensure_row_sizes(self, font: QFont, width: int, count: int) -> None:
        layout = (font.key(), width)
        if layout != self._row_sizes_for or len(self._row_sizes) != count:
            self._row_sizes = [None] * count
            self._row_size_keys.clear()
            self._row_sizes_for = layout
            self._row_sizes_font = QFont(font)
            self._unmeasured.clear()
            self._dirty_visible_rows.clear()

    def splice_row_sizes(self, head: int, removed: int, added: int, changed: int) -> None:
        if self._row_sizes_for is None:
            return
        sizes = self._row_sizes
        if removed > changed:
            del_start = head + changed
            del_end = head + removed
            for kept in sizes[del_start:del_end]:
                if kept is not None:
                    self._unkeep(kept)
            del sizes[del_start:del_end]
        if added > changed:
            ins_at = head + changed
            sizes[ins_at:ins_at] = [None] * (added - changed)
        for row in range(head, min(head + changed, len(sizes))):
            if (kept := sizes[row]) is not None:
                self._unkeep(kept)
            sizes[row] = None
        # Re-index surviving kept.row indices and _unmeasured indices after splice
        if removed != added:
            delta = added - removed
            for idx in range(head, len(sizes)):
                kept = sizes[idx]
                if kept is not None:
                    kept.row = idx
            if self._unmeasured:
                self._unmeasured = {
                    r if r < head else r + delta
                    for r in self._unmeasured
                    if r < head or r >= head + removed
                }
            if self._dirty_visible_rows:
                self._dirty_visible_rows = {
                    r if r < head else r + delta
                    for r in self._dirty_visible_rows
                    if r < head or r >= head + removed
                }

    def mark_rows_changed(self, rows: Iterator[int]) -> None:
        sizes = self._row_sizes
        for row in rows:
            if 0 <= row < len(sizes):
                if (kept := sizes[row]) is not None:
                    self._unkeep(kept)
                sizes[row] = None

    def _unkeep(self, kept: RowSize) -> None:
        under = self._row_size_keys.get(kept.key)
        if under is None:
            return
        try:
            under.remove(kept)
        except ValueError:
            return
        if not under:
            del self._row_size_keys[kept.key]

    def keep_row_size(self, row: int, key: Hashable, size: QSize, font: QFont, *, estimated: bool = False) -> None:
        sizes, layout = self._row_sizes, self._row_sizes_for
        if layout is None:
            return
        if row >= len(sizes) or size.width() != layout[1]:
            return
        if (existing := sizes[row]) is not None:
            self._unkeep(existing)
        kept = RowSize(key, size, self._row_sizes_font, estimated, row)
        sizes[row] = kept
        self._row_size_keys.setdefault(key, []).append(kept)

    def kept_size(self, row: int, *, measured: bool = False) -> QSize | None:
        if row < 0 or row >= len(self._row_sizes):
            return None
        kept = self._row_sizes[row]
        if kept is None:
            return None
        return kept.usable_size(measured)

    def kept_row(self, row: int, *, measured: bool = False) -> RowSize | None:
        if row < 0 or row >= len(self._row_sizes):
            return None
        kept = self._row_sizes[row]
        if kept is None:
            return None
        return kept.usable_row(measured)

    def measure_row(self, row: int, fragment, font: QFont, width: int, *, allow_estimate: bool) -> tuple[int, int, bool]:
        """Return `(height, extent_width, is_estimated)` for `row` at `width`."""
        if not fragment.has_blocks:
            return 0, width, False
        kept = self.kept_row(row, measured=not allow_estimate)
        if kept is not None and (_found := kept.measured_metrics(width, self)) is not None:
            return _found
        key = self.fragment_key(fragment, font, width)
        size = self.measured_size_for(key, width)
        if size is not None:
            self.keep_row_size(row, key, size, font, estimated=False)
            return size.height(), self.hinted_width(key, width), False
        if allow_estimate:
            self._unmeasured.add(row)
            if not self._scroll_paused and not self._measure_timer.isActive():
                self._measure_timer.start()
            est = self.estimated_size(fragment, font, width)
            self.keep_row_size(row, key, est, font, estimated=True)
            return est.height(), width, True
        document = self.final_document_for(fragment, font, width)
        if document is None:
            est = self.estimated_size(fragment, font, width)
            return est.height(), width, True
        size = self.measured_size_for(key, width)
        if size is None:
            height = math.ceil(document.size().height()) + self.ROW_PADDING
            size = QSize(width, height)
            if key in self._prepared:
                self._record_measured_size(key, width, size)
        else:
            height = size.height()
        self.keep_row_size(row, key, size, font, estimated=False)
        return height, self.hinted_width(key, width), False

    def row_document_for(self, fragment, font: QFont, width: int) -> QTextDocument:
        document = self.final_document_for(fragment, font, width)
        if document is None:
            document = self.new_document(font, width)
            document.setPlainText(self.row_text(fragment))
        return document

    def _measure_slice(self) -> None:
        if self._stopped or self._scroll_paused:
            return
        if not self.view.isVisible():
            return
        target = self.view.measure_slice_rows()
        if target is None or not self._unmeasured:
            self._unmeasured.clear()
            return
        fragments, reader, font, width = target
        count = len(fragments)
        waiting = sorted((row for row in self._unmeasured if 0 <= row < count),
                         key=lambda row: abs(row - reader))
        self._unmeasured.clear()
        self.ensure_row_sizes(font, width, count)
        started = time.monotonic()
        updates: list[tuple[int, int, int]] = []
        index = 0
        total = len(waiting)
        while index < total and time.monotonic() - started < self.MEASURE_SLICE_SECONDS:
            row = waiting[index]
            index += 1
            if self.kept_size(row, measured=True) is None:
                h, ext, est = self.measure_row(row, fragments[row], font, width, allow_estimate=False)
                if not est:
                    updates.append((row, h, ext))
        if index < total:
            self._unmeasured.update(waiting[index:])
        if updates:
            self.view.apply_measured_rows(updates)
        if self._unmeasured and not self._scroll_paused:
            self._measure_timer.start()

    def forget_rows(self) -> None:
        self._prepared.clear()
        self._pending.clear()
        self.release_documents()
        self._metrics.clear()
        self.forget_row_sizes()

    def cleanup(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        self.preparing = False
        app = QGuiApplication.instance()
        if app is not None:
            try:
                app.applicationStateChanged.disconnect(self._application_state_changed)
            except (RuntimeError, TypeError):
                pass
        for timer in (self._viewport_update_timer, self._measure_timer, self._suspend_release_timer):
            if shiboken6.isValid(timer):
                timer.stop()
        self.preparer.clear()
        self.stop_preparation()
        self.preparer.stop()
        self._pending.clear()
        self.release_documents()

class AskedRowPreparer(RowsAsked, RowPreparer):
    """pyqt-reactive's place for a row's preparation, answered by the shared `RowsAsked`: a
    row the view draws unprepared is rendered by the worker processes and held by the
    delegate, as a row the pager prepared is."""

    def __init__(self, rows: HistoryRowDelegate, batch: int) -> None:
        RowsAsked.__init__(self, rows, batch)
        RowPreparer.__init__(self, rows._rows_prepared)

    def prepare(self, key, work: QtRowPreparation) -> None:
        self.ask((key, work))

    def clear(self) -> None:
        self.drop()
