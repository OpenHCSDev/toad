"""Prefix-sum virtual row canvas and text-inversion tap highlight for Qt histories.

Replaces `QListView` + `QAbstractListModel` + `QStyledItemDelegate` on `QtHistoryWindow`
with a direct `QAbstractScrollArea` backed by a flat prefix-sum height table:

- O(log N) row lookup (`bisect_right`), O(1) row rect and tail-append offset maintenance;
- zero `QAbstractItemView::verticalScrollbarValueChanged -> indexAt` scans on scroll ticks;
- zero `QListView::doItemsLayout` full-model walks or `QModelIndex`/`QStyleOptionViewItem`
  Shiboken wrapper churn on paint;
- skips `QTextDocument::idealWidth()` second-pass layout on rows without `<pre` blocks;
- nominal `TapHighlight` family inverting the actual tapped text/link color directly inside
  the live `QTextDocument` layout instead of painting stale pixel boxes over cached tiles.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterator
from contextlib import contextmanager
import math
import time

from PySide6.QtCore import QPoint, QRect, Qt
from PySide6.QtGui import QFont, QPainter, QRegion
from PySide6.QtWidgets import QAbstractScrollArea, QWidget

from toad.arrivals import SETTLED_ARRIVAL, ViewportArrivalState
from toad.qt.qt_types import as_qwidget
from toad.qt.surface_document import QtSurfaceDocument
from toad.qt.row_tiles import HeldDirectPaintClip
from toad.qt.tap_highlight import NO_TAP_HIGHLIGHT, TapHighlight

class ViewportCanvas:
    """Shared canvas surface exposed to row delegates for tap highlights and unified viewport
    arrival animation (`ViewportArrivalState`). Both `DetachedCanvas` and `VirtualRowCanvas`
    inherit it; `QtHistoryWindow` overrides arrivals via `AnimatesArrivals` ahead in its MRO."""

    tap_highlight: TapHighlight = NO_TAP_HIGHLIGHT
    has_active_arrivals: bool = False
    arrival_slide_distance: float = 0.0

    def surface_document(self, renderer) -> QtSurfaceDocument:
        """A detached canvas has no client observation context to lend."""
        return QtSurfaceDocument()

    def arrival_state(self, key: object, row_height: float = 0.0) -> ViewportArrivalState:
        return SETTLED_ARRIVAL

    def arrival_opacity(self, key: object) -> float | None:
        return None

    def row_painted(self, fragment, rect: QRect) -> None:
        pass

class DetachedCanvas(ViewportCanvas):
    """Rows no canvas draws yet: nothing to lay out again or repaint, and no viewport width."""

    def rows_changed(self) -> None:
        pass

    def rows_repainted(self, rows: tuple[int, ...] = ()) -> None:
        pass

    def viewport_width(self) -> int:
        return 0

    def estimating(self) -> bool:
        return False

    def invalidate_row_height(self, row: int) -> None:
        pass

    def row_is_visible(self, row: int) -> bool:
        return False

    def update_row(self, row: int, extra_bottom: int = 0) -> None:
        pass

    def apply_measured_rows(self, updates: list[tuple[int, int, int]]) -> None:
        pass

    def measure_slice_rows(self) -> tuple[tuple, int, QFont, int] | None:
        return None

    def backing_device(self) -> QWidget | None:
        return None

    def isVisible(self) -> bool:
        return False

class FragmentRowList:
    """Flat list of shown fragments with O(1) key->row lookup and minimal head/tail diffing
    (replaces `HistoryRows(QAbstractListModel)` with zero Qt model-index overhead)."""

    def __init__(self, canvas: VirtualRowCanvas) -> None:
        self._canvas = canvas
        self.fragments: tuple = ()
        self._rows: dict = {}

    def rowCount(self) -> int:
        return len(self.fragments)

    def row_of(self, key: object) -> int:
        return self._rows.get(key, -1)

    def show(self, fragments: tuple) -> None:
        old = self.fragments
        same = min(len(old), len(fragments))
        head = next((row for row in range(same) if old[row] is not fragments[row]), same)
        tail = 0
        while tail < same - head and old[-1 - tail] is fragments[-1 - tail]:
            tail += 1
        removed, added = len(old) - head - tail, len(fragments) - head - tail
        if removed == 0 and added == 0:
            return
        if head == 0 and tail == 0:
            shift = self._window_shift(old, fragments)
            if shift is not None:
                drop_head, add_head, overlap = shift
                drop_tail = len(old) - (drop_head + overlap)
                add_tail = len(fragments) - (add_head + overlap)
                self._set(fragments, 0)
                if drop_tail or add_tail:
                    self._canvas._rows_spliced(
                        drop_head + overlap, drop_tail, add_tail, min(drop_tail, add_tail),
                    )
                if drop_head or add_head:
                    self._canvas._rows_spliced(0, drop_head, add_head, min(drop_head, add_head))
                return
        changed = min(removed, added)
        self._set(fragments, head)
        self._canvas._rows_spliced(head, removed, added, changed)

    def _window_shift(self, old: tuple, fragments: tuple) -> tuple[int, int, int] | None:
        """Detect a sliding-window splice (prepend + tail eviction, or head eviction + append)
        where an interior slice of `old` survives verbatim inside `fragments`, preserving every
        surviving row's measured height and `RowSize` instead of invalidating all rows."""
        if not old or not fragments:
            return None
        first_old = old[0]
        add_head = next((i for i, fragment in enumerate(fragments) if fragment is first_old), -1)
        if add_head > 0:
            limit = min(len(old), len(fragments) - add_head)
            overlap = 0
            while overlap < limit and old[overlap] is fragments[add_head + overlap]:
                overlap += 1
            if overlap > 0:
                return 0, add_head, overlap
        drop_head = self._rows.get(fragments[0].key, -1)
        if 0 < drop_head < len(old) and old[drop_head] is fragments[0]:
            limit = min(len(old) - drop_head, len(fragments))
            overlap = 0
            while overlap < limit and old[drop_head + overlap] is fragments[overlap]:
                overlap += 1
            if overlap > 0:
                return drop_head, 0, overlap
        return None

    def _set(self, fragments: tuple, first: int) -> None:
        if fragments is self.fragments:
            return
        rows = self._rows if first else {}
        if first:
            for key in [k for k, r in rows.items() if r >= first]:
                del rows[key]
        for row in range(first, len(fragments)):
            rows.setdefault(fragments[row].key, row)
        self.fragments = fragments
        self._rows = rows

    def changed(self, fragments: tuple) -> None:
        indices = [row for fragment in fragments if (row := self.row_of(fragment.key)) >= 0]
        if indices:
            self._canvas._rows_data_changed(indices)

class VirtualRowCanvas(QAbstractScrollArea, ViewportCanvas):
    """Direct-paint, O(log N) prefix-sum virtual scroll area for variable-height rows.

    Scrolls the uncovered viewport rectangle in place (`viewport.scroll(dx, dy, clear)`)
    and repaints only rows intersecting the dirty clip rectangle — zero `QListView`
    `indexAt` scans on scroll, zero `QModelIndex` or `QStyleOptionViewItem` allocations.
    """

    END_SLACK = 10
    MEASURED_VIEWPORTS = 1.25
    OFFSCREEN_MEASURED_VIEWPORTS = 0.5

    def __init__(self, rows, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.rows = rows
        rows.bind_view(self)
        self.model_rows = FragmentRowList(self)
        self._heights: list[int] = []
        self._extents: list[int] = []
        self._estimated: list[bool] = []
        self._offsets: list[int] = [0]
        self._dirty_offset_from = 0
        self._dirty_heights: set[int] = set()
        self._unmeasured_rows: set[int] = set()
        self._max_extent = 0
        self._max_extent_dirty = False
        self._layout_width_measured = 0
        self._layout_font_key = ""
        self._layout_pending = False
        self._layouts = 0
        self._geometry_revision = 0
        self._painted_geometry_revision = -1
        self._estimating = False
        self._scroll_cover_cache: tuple[QRect, list[QRect], list[QRect], QRect, QRegion | None] | None = None
        self._defer_splice_repaint = False
        self._splice_needs_repaint = False
        self._reflowed = False
        self._last_scroll_direction = -1
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

    @property
    def geometry_revision(self) -> int:
        return self._geometry_revision

    def viewport_width(self) -> int:
        return self.viewport().width()

    def estimating(self) -> bool:
        return self._estimating

    def invalidate_row_height(self, row: int) -> None:
        """Mark `row` for re-measurement on the next `do_layout()` without overwriting its
        current positive height mid-frame; setting `_heights[row] = -1` before layout runs
        would collapse the row to 0 px in any `paintEvent` firing before the update timer."""
        if 0 <= row < len(self._heights):
            self._dirty_heights.add(row)

    def apply_measured_rows(self, updates: list[tuple[int, int, int]]) -> None:
        if not updates:
            return
        with self.keeping_end() if self.at_end else self.holding_position():
            for row, height, extent in updates:
                self._set_row_geometry(row, height, extent, False)
            self.schedule_layout()
        self.viewport().update()

    def measure_slice_rows(self) -> tuple[tuple, int, QFont, int] | None:
        fragments = self.model_rows.fragments
        if not fragments:
            return None
        return fragments, self.reader_row(), self.font(), self.viewport_width() or 800

    def backing_device(self) -> QWidget:
        return self

    def _ensure_offsets(self) -> None:
        heights = self._heights
        count = len(heights)
        offsets = self._offsets
        if self._dirty_offset_from > count and len(offsets) == count + 1:
            return
        if len(offsets) != count + 1:
            if len(offsets) < count + 1:
                offsets.extend([0] * (count + 1 - len(offsets)))
            else:
                del offsets[count + 1:]
        start = min(self._dirty_offset_from, count)
        if start <= count:
            acc = offsets[start] if start > 0 else 0
            if start == 0:
                offsets[0] = 0
            for i in range(start, count):
                h = heights[i]
                acc += h if h > 0 else 0
                offsets[i + 1] = acc
            self._dirty_offset_from = count + 1

    def total_height(self) -> int:
        self._ensure_offsets()
        return self._offsets[-1]

    def _set_row_geometry(self, row: int, height: int, extent: int, estimated: bool) -> None:
        if 0 <= row < len(self._heights):
            if self._heights[row] != height:
                below_viewport = (
                    row < self._dirty_offset_from
                    and row < len(self._offsets)
                    and self._offsets[row] >= self.verticalScrollBar().value() + self.viewport().height()
                )
                self._heights[row] = height
                if not below_viewport:
                    self._geometry_revision += 1
                if row < self._dirty_offset_from:
                    self._dirty_offset_from = row
            if height >= 0:
                self._unmeasured_rows.discard(row)
            old_extent = self._extents[row]
            self._extents[row] = extent
            self._estimated[row] = estimated
            if extent > self._max_extent:
                self._max_extent = extent
            elif old_extent >= self._max_extent and extent < old_extent:
                self._max_extent_dirty = True

    def _rows_spliced(self, head: int, removed: int, added: int, changed: int) -> None:
        self.rows.splice_row_sizes(head, removed, added, changed)
        if removed > changed:
            del_start, del_end = head + changed, head + removed
            if any(ext >= self._max_extent for ext in self._extents[del_start:del_end]):
                self._max_extent_dirty = True
            del self._heights[del_start:del_end]
            del self._extents[del_start:del_end]
            del self._estimated[del_start:del_end]
        if added > changed:
            ins_at = head + changed
            n = added - changed
            self._heights[ins_at:ins_at] = [-1] * n
            self._extents[ins_at:ins_at] = [0] * n
            self._estimated[ins_at:ins_at] = [False] * n
        for row in range(head, head + changed):
            if self._extents[row] >= self._max_extent:
                self._max_extent_dirty = True
            self._heights[row] = -1
            self._extents[row] = 0
            self._estimated[row] = False
        delta = added - removed
        if self._dirty_heights:
            self._dirty_heights = {
                r if r < head else r + delta
                for r in self._dirty_heights
                if r < head or r >= head + removed
            }
        if self._unmeasured_rows:
            self._unmeasured_rows = {
                r if r < head else r + delta
                for r in self._unmeasured_rows
                if r < head or r >= head + removed
            }
        if added > 0:
            self._unmeasured_rows.update(range(head, head + added))
        if head < self._dirty_offset_from:
            self._dirty_offset_from = head
        self._geometry_revision += 1
        self._layout_pending = True
        if self._defer_splice_repaint:
            self._splice_needs_repaint = True
        else:
            self.viewport().update()

    @contextmanager
    def _deferring_splice_repaint(self) -> Iterator[None]:
        """Defer viewport invalidation across a splice + layout + scroll-compensation pass so
        purely off-screen prepends above the viewport keep GPU-blitted pixels intact."""
        was_deferring = self._defer_splice_repaint
        self._defer_splice_repaint = True
        self._splice_needs_repaint = False
        try:
            yield
        finally:
            self._defer_splice_repaint = was_deferring

    def visible_geometry_snapshot(self) -> tuple[tuple[object, int, int], ...]:
        """Return `(fragment.key, viewport_y, height)` for every row intersecting the viewport."""
        fragments = self.model_rows.fragments
        count = len(fragments)
        if count == 0 or len(self._heights) != count:
            return ()
        vp_h = self.viewport().height()
        if vp_h <= 0:
            return ()
        self._ensure_offsets()
        scroll_y = self.verticalScrollBar().value()
        total_h = self._offsets[count]
        if scroll_y >= total_h:
            return ()
        first = max(0, bisect_right(self._offsets, max(0, scroll_y)) - 1)
        last = min(count - 1, bisect_right(self._offsets, min(total_h - 1, scroll_y + vp_h - 1)) - 1)
        out: list[tuple[object, int, int]] = []
        for row in range(first, last + 1):
            h = self._heights[row]
            if h <= 0:
                continue
            y = self._offsets[row] - scroll_y
            if y >= vp_h:
                break
            if y + h > 0:
                out.append((fragments[row].key, y, h))
        return tuple(out)

    def _rows_data_changed(self, indices: list[int]) -> None:
        self.rows.mark_rows_changed(iter(indices))
        for row in indices:
            if 0 <= row < len(self._heights):
                self.invalidate_row_height(row)
        self._geometry_revision += 1
        self._layout_pending = True
        if self._defer_splice_repaint:
            self._splice_needs_repaint = True
        else:
            self.viewport().update()

    def row_at_y(self, content_y: int) -> int:
        """Index of the row spanning `content_y` (content coordinates), or -1 when empty."""
        count = len(self._heights)
        if count == 0:
            return -1
        self._ensure_offsets()
        total = self._offsets[count]
        if total <= 0 or content_y < 0 or content_y >= total:
            return -1
        row = bisect_right(self._offsets, content_y) - 1
        if row < 0:
            return 0
        if row >= count:
            return count - 1
        # Collapsed trailing parts have height 0; bisect_right lands on the first positive-height
        # row sharing the same offset (or the last 0-height row at the boundary).
        while row < count - 1 and self._heights[row] <= 0:
            row += 1
        return row

    def row_at_point(self, point: QPoint) -> int:
        """Index of the row under viewport point `point`, or -1."""
        if not self.viewport().rect().contains(point):
            return -1
        return self.row_at_y(self.verticalScrollBar().value() + point.y())

    def row_rect(self, row: int) -> QRect:
        """Viewport-coordinate rectangle of `row` in O(1)."""
        if row < 0 or row >= len(self._heights):
            return QRect()
        self._ensure_offsets()
        h = self._heights[row]
        if h <= 0:
            return QRect()
        vp_w = self.viewport().width()
        w = max(vp_w, self._extents[row])
        top = self._offsets[row] - self.verticalScrollBar().value()
        left = -self.horizontalScrollBar().value()
        return QRect(left, top, w, h)

    def row_is_visible(self, row: int) -> bool:
        """Whether `row` currently intersects the viewport in O(1)."""
        if row < 0 or row >= len(self._heights) or self._heights[row] <= 0:
            return False
        self._ensure_offsets()
        top = self._offsets[row] - self.verticalScrollBar().value()
        return top + self._heights[row] > 0 and top < self.viewport().height()

    def update_row(self, row: int, extra_bottom: int = 0) -> None:
        """Invalidate only `row`'s visible rectangle in the viewport (plus `extra_bottom`
        pixels below it while a local upward arrival slide is running)."""
        rect = self.row_rect(row)
        if not rect.isEmpty():
            if extra_bottom > 0:
                rect = rect.adjusted(0, 0, 0, extra_bottom)
            clipped = rect.intersected(self.viewport().rect())
            if not clipped.isEmpty():
                self.viewport().update(clipped)

    def scroll_to_row(self, row: int) -> None:
        """Scroll so `row` starts at the top of the viewport."""
        if row < 0 or row >= len(self._heights):
            return
        self.execute_layout()
        self._ensure_offsets()
        bar = self.verticalScrollBar()
        bar.setValue(min(bar.maximum(), max(bar.minimum(), self._offsets[row])))

    def schedule_layout(self) -> None:
        self._layout_pending = True

    def execute_layout(self) -> None:
        if self._layout_pending or self._dirty_heights or self._dirty_offset_from <= len(self._heights):
            self.do_layout()

    @property
    def at_end(self) -> bool:
        bar = self.verticalScrollBar()
        return bar.value() >= bar.maximum() - self.END_SLACK

    @property
    def at_start(self) -> bool:
        bar = self.verticalScrollBar()
        return bar.value() <= bar.minimum()

    def follow_end(self) -> None:
        bar = self.verticalScrollBar()
        bar.setValue(bar.maximum())

    @contextmanager
    def keeping_end(self) -> Iterator[None]:
        was_at_end = self.at_end
        yield
        if was_at_end:
            self.execute_layout()
            self.follow_end()

    @contextmanager
    def holding_position(self) -> Iterator[None]:
        top_row = self.row_at_y(self.verticalScrollBar().value())
        key = self.model_rows.fragments[top_row].key if 0 <= top_row < len(self.model_rows.fragments) else None
        offset = self.row_rect(top_row).top() if key is not None else 0
        yield
        if key is None:
            return
        self.execute_layout()
        new_row = self.model_rows.row_of(key)
        if new_row < 0:
            return
        moved = self.row_rect(new_row).top() - offset
        bar = self.verticalScrollBar()
        bar.setValue(bar.value() + moved)

    @property
    def reads_end(self) -> bool:
        """Whether the next layout shows the last rows."""
        return self.at_end

    def reader_row(self) -> int:
        count = len(self.model_rows.fragments)
        if count == 0:
            return 0
        if self.reads_end:
            return count - 1
        top = self.row_at_y(self.verticalScrollBar().value())
        return top if top >= 0 else count - 1

    def do_layout(self) -> None:
        """Measure rows within `MEASURED_VIEWPORTS` of the reader, estimate the rest,
        rebuild dirty prefix sums, and sync scroll bar ranges."""
        self._layout_pending = False
        fragments = self.model_rows.fragments
        count = len(fragments)
        if count == 0:
            self._heights.clear()
            self._extents.clear()
            self._estimated.clear()
            self._dirty_heights.clear()
            self._unmeasured_rows.clear()
            self._offsets = [0]
            self._dirty_offset_from = 1
            self._max_extent = 0
            self._max_extent_dirty = False
            self._sync_scrollbars()
            self._layouts += 1
            return
        font = self.font()
        width = self.viewport_width() or 800
        font_key = font.key()
        if width != self._layout_width_measured or font_key != self._layout_font_key or len(self._heights) != count:
            if self._layout_width_measured > 0 and (
                width != self._layout_width_measured or font_key != self._layout_font_key
            ):
                self._reflowed = True
            self._heights = [-1] * count
            self._extents = [0] * count
            self._estimated = [False] * count
            self._dirty_heights.clear()
            self._unmeasured_rows = set(range(count))
            self._dirty_offset_from = 0
            self._max_extent = width
            self._max_extent_dirty = False
            self._layout_width_measured = width
            self._layout_font_key = font_key
            self._geometry_revision += 1
        elif self._dirty_heights:
            dirty = self._dirty_heights
            self._dirty_heights = set()
            for row in dirty:
                if 0 <= row < count:
                    if self._extents[row] >= self._max_extent:
                        self._max_extent_dirty = True
                    self._heights[row] = -1
                    self._estimated[row] = False
                    self._unmeasured_rows.add(row)
                    if row < self._dirty_offset_from:
                        self._dirty_offset_from = row
        self.rows.ensure_row_sizes(font, width, count)
        reader = min(count - 1, max(0, self.reader_row()))
        vp_h = max(1, self.viewport().height())
        if self.rows._scroll_paused:
            visible_reach = vp_h
            offscreen_reach = 0
        else:
            visible_reach = math.ceil(self.MEASURED_VIEWPORTS * vp_h)
            offscreen_reach = math.ceil(self.OFFSCREEN_MEASURED_VIEWPORTS * vp_h)
        if self.reads_end:
            directions = ((range(reader - 1, -1, -1), visible_reach), (range(reader, count), offscreen_reach))
        else:
            directions = ((range(reader, count), visible_reach), (range(reader - 1, -1, -1), offscreen_reach))
        # Measure visible rows synchronously (with small off-screen padding) so prepend/layout
        # stays inside a 120 Hz frame budget; remaining off-screen rows measure in 3 ms idle slices.
        for seq, reach in directions:
            covered = 0
            for row in seq:
                if covered >= reach:
                    break
                if self._heights[row] < 0 or self._estimated[row]:
                    h, ext, est = self.rows.measure_row(row, fragments[row], font, width, allow_estimate=False)
                    self._set_row_geometry(row, h, ext, est)
                covered += max(0, self._heights[row])
        # During an upward fling, opportunistically measure already-prepared rows just above
        # the viewport within 1.5 ms so incoming rows land at exact height instead of estimates.
        if self.rows._scroll_paused and not self.reads_end and self._last_scroll_direction < 0:
            ahead_reach = math.ceil(0.75 * vp_h)
            ahead_deadline = time.monotonic() + 0.0015
            covered = 0
            for row in range(reader - 1, -1, -1):
                if covered >= ahead_reach or time.monotonic() >= ahead_deadline:
                    break
                if self._heights[row] < 0 or self._estimated[row]:
                    frag = fragments[row]
                    key = self.rows.preparation_key_for(frag, font, width)
                    if key in self.rows._prepared:
                        h, ext, est = self.rows.measure_row(row, frag, font, width, allow_estimate=False)
                        self._set_row_geometry(row, h, ext, est)
                covered += max(0, self._heights[row])
        # Estimate only newly unmeasured rows away from the reader (measured between frames),
        # avoiding an O(N) full scan over already-measured rows on every layout pass.
        if self._unmeasured_rows:
            self._estimating = True
            try:
                for row in tuple(self._unmeasured_rows):
                    if 0 <= row < count and self._heights[row] < 0:
                        h, ext, est = self.rows.measure_row(row, fragments[row], font, width, allow_estimate=True)
                        self._set_row_geometry(row, h, ext, est)
                    else:
                        self._unmeasured_rows.discard(row)
            finally:
                self._estimating = False
        self._ensure_offsets()
        if self._max_extent_dirty:
            self._max_extent = max(width, max(self._extents, default=width))
            self._max_extent_dirty = False
        elif width > self._max_extent:
            self._max_extent = width
        self._sync_scrollbars()
        self._layouts += 1

    def _sync_scrollbars(self) -> None:
        vp = self.viewport()
        vp_h = max(1, vp.height())
        vp_w = max(1, vp.width())
        total_h = self.total_height()
        vbar = self.verticalScrollBar()
        vbar.setPageStep(vp_h)
        vbar.setSingleStep(max(16, vp_h // 12))
        vbar.setRange(0, max(0, total_h - vp_h))
        hbar = self.horizontalScrollBar()
        hbar.setPageStep(vp_w)
        hbar.setSingleStep(20)
        hbar.setRange(0, max(0, self._max_extent - vp_w))

    def rows_changed(self) -> None:
        with self.keeping_end() if self.at_end else self.holding_position():
            self.schedule_layout()
        self.viewport().update()

    def rows_repainted(self, rows: tuple[int, ...] = ()) -> None:
        for row in rows:
            self.update_row(row)

    def _floating_cover_widgets(self):
        viewport = self.viewport()
        for child in self.children():
            widget = as_qwidget(child)
            if widget is not None and widget is not viewport:
                yield widget

    def _compute_floating_covers(self) -> tuple[list[QRect], list[QRect]]:
        area = self.viewport().geometry()
        top_left = area.topLeft()
        covers: list[QRect] = []
        opaque: list[QRect] = []
        for widget in self._floating_cover_widgets():
            if widget.isVisible():
                geo = widget.geometry()
                if geo.intersects(area):
                    rect = geo.intersected(area).translated(-top_left)
                    covers.append(rect)
                    if widget.testAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent):
                        opaque.append(rect)
        return covers, opaque

    def floating_covers(self) -> tuple[list[QRect], list[QRect]]:
        """Return `(all_covers, opaque_covers)` for visible child widgets overlapping
        the viewport. Opaque covers (`WA_OpaquePaintEvent`) completely occlude the
        viewport pixels underneath them so `scrollContentsBy` does not invalidate
        hidden strips on every scroll frame."""
        return self._compute_floating_covers()

    def floating_over(self) -> list[QRect]:
        return self.floating_covers()[0]

    @staticmethod
    def uncovered(rect: QRect, covers: list[QRect]) -> QRect:
        ordered = covers if len(covers) <= 1 else sorted(covers, key=lambda c: c.width() * c.height(), reverse=True)
        for cover in ordered:
            if not rect.intersects(cover):
                continue
            left, top, width, height = rect.left(), rect.top(), rect.width(), rect.height()
            bands = (
                QRect(left, top, width, cover.top() - top),
                QRect(left, cover.bottom() + 1, width, rect.bottom() - cover.bottom()),
                QRect(left, top, cover.left() - left, height),
                QRect(cover.right() + 1, top, rect.right() - cover.right(), height),
            )
            rect = max(bands, key=lambda band: max(0, band.width()) * max(0, band.height()))
            if rect.width() <= 0 or rect.height() <= 0:
                return QRect()
        return rect

    def scrollContentsBy(self, dx: int, dy: int) -> None:  # noqa: N802 - Qt virtual method name
        if self._defer_splice_repaint:
            return
        if dy != 0:
            # dy > 0 scrolls content downward (revealing older rows above the viewport -> -1).
            self._last_scroll_direction = -1 if dy > 0 else 1
        viewport = self.viewport()
        if self._painted_geometry_revision != self._geometry_revision or self.has_active_arrivals:
            viewport.update()
            return
        vp_rect = viewport.rect()
        covers, opaque = self.floating_covers()
        if not covers or dx:
            viewport.scroll(dx, dy)
            return
        cached = self._scroll_cover_cache
        if cached is not None and cached[0] == vp_rect and (
            (cached[1] is covers and cached[2] is opaque)
            or (cached[1] == covers and cached[2] == opaque)
        ):
            clear, dirty = cached[3], cached[4]
        else:
            clear = self.uncovered(vp_rect, covers)
            if clear.isEmpty():
                dirty = None
            elif (
                len(covers) == 1
                and len(opaque) == 1
                and clear.width() * clear.height() + opaque[0].width() * opaque[0].height()
                == vp_rect.width() * vp_rect.height()
            ):
                dirty = None
            else:
                region = QRegion(vp_rect).subtracted(QRegion(clear))
                for rect in opaque:
                    region = region.subtracted(QRegion(rect))
                dirty = None if region.isEmpty() else region
            self._scroll_cover_cache = (vp_rect, covers, opaque, clear, dirty)
        if clear.isEmpty():
            viewport.scroll(dx, dy)
            return
        viewport.scroll(dx, dy, clear)
        if dirty is not None:
            viewport.update(dirty)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        paint_started = time.monotonic()
        if self._layout_pending:
            self.do_layout()
        viewport = self.viewport()
        vp_rect = viewport.rect()
        dirty = event.region()
        clip = dirty.boundingRect().intersected(vp_rect)
        if clip.isEmpty():
            return
        dirty_clip = HeldDirectPaintClip(dirty)
        painter = QPainter(viewport)
        animating = self.has_active_arrivals
        try:
            bg_color = self.rows.background_qcolor()
            fragments = self.model_rows.fragments
            count = len(fragments)
            if count == 0:
                painter.fillRect(clip, bg_color)
                return
            self._ensure_offsets()
            scroll_y = self.verticalScrollBar().value()
            scroll_x = self.horizontalScrollBar().value()
            vp_w = vp_rect.width()
            total_h = self._offsets[count]
            top_y = scroll_y + clip.top()
            bot_y = scroll_y + clip.bottom()
            slide_pad = int(math.ceil(self.arrival_slide_distance)) if animating else 0
            if top_y >= total_h + slide_pad:
                painter.fillRect(clip, bg_color)
                return
            first = max(0, bisect_right(self._offsets, max(0, top_y - slide_pad)) - 1)
            last = min(count - 1, bisect_right(self._offsets, min(total_h - 1, bot_y)) - 1)
            last_bottom = -1
            self.rows.begin_paint(painter, vp_rect, animating=animating, dirty=dirty_clip)
            try:
                for row in range(first, last + 1):
                    h = self._heights[row]
                    if h <= 0:
                        continue
                    y = self._offsets[row] - scroll_y
                    if y > clip.bottom():
                        break
                    if y + h + slide_pad - 1 < clip.top():
                        continue
                    row_w = max(vp_w, self._extents[row])
                    rect = QRect(-scroll_x, y, row_w, h)
                    self.rows.paint_row(painter, row, fragments[row], rect, dirty_clip)
                    last_bottom = y + h
            finally:
                self.rows.end_paint()
            # Fill any empty area below the final row (settled or beyond an arriving row's slide).
            if last_bottom >= 0 and last_bottom <= clip.bottom():
                tail_slide = (
                    round(self.arrival_state(fragments[last].key, self._heights[last]).offset_y)
                    if animating else 0
                )
                fill_top = max(clip.top(), last_bottom + tail_slide)
                if fill_top <= clip.bottom():
                    painter.fillRect(QRect(clip.left(), fill_top, clip.width(), clip.bottom() - fill_top + 1), bg_color)
            elif last_bottom < 0:
                painter.fillRect(clip, bg_color)
        finally:
            painter.end()
        if animating:
            self._painted_geometry_revision = -1
        elif self._painted_geometry_revision != self._geometry_revision:
            if clip.contains(vp_rect):
                self._painted_geometry_revision = self._geometry_revision
            else:
                _, opaque = self.floating_covers()
                if opaque:
                    uncovered = QRegion(vp_rect)
                    for rect in opaque:
                        uncovered = uncovered.subtracted(QRegion(rect))
                    if uncovered.subtracted(dirty).isEmpty():
                        self._painted_geometry_revision = self._geometry_revision
        self.after_paint((time.monotonic() - paint_started) * 1000.0)

    def after_paint(self, paint_elapsed_ms: float = 0.0) -> None:
        """Hook invoked after `paintEvent` finishes; subclasses may warm off-screen tiles."""

    def _layout_for_resize(self) -> None:
        """Perform the synchronous layout pass for a visible `resizeEvent`; subclasses that
        anchor reader scroll position (`QtHistoryWindow`) override to preserve it."""
        self.do_layout()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        width_changed = self.isVisible() and event.size().width() != event.oldSize().width()
        if width_changed:
            self.rows.width_changed()
            self._layout_width_measured = 0
            self._layout_pending = True
        super().resizeEvent(event)
        if not self.isVisible():
            return
        if self._layout_pending:
            self._layout_for_resize()
            if width_changed:
                self.viewport().update()
        else:
            self._sync_scrollbars()
