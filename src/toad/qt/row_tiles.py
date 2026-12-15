"""Backing-store-matched physical-pixel QImage tile cache and paint-clip helpers for Qt history rows."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import OrderedDict
from dataclasses import dataclass

from PySide6.QtCore import QRect, QSize
from PySide6.QtGui import QImage, QPainter, QRegion
from PySide6.QtWidgets import QWidget
from toad.client.presentation_budget import NativePresentation
from toad.qt.qt_types import qimage_format


def widget_backing_format(widget: QWidget) -> QImage.Format:
    """Match a widget's live backing store `QImage.Format` so tile blits hit memcpy fast paths."""
    backing = widget.backingStore()
    if backing is not None:
        fmt = qimage_format(backing.paintDevice())
        if fmt is not None:
            return fmt
    return QImage.Format.Format_ARGB32_Premultiplied


def painter_backing_format(painter: QPainter) -> QImage.Format:
    """Return `painter.device()`'s valid `QImage.Format`, or `ARGB32_Premultiplied`."""
    fmt = qimage_format(painter.device())
    return fmt if fmt is not None else QImage.Format.Format_ARGB32_Premultiplied


def resolve_backing_format(widget: QWidget, painter: QPainter) -> QImage.Format:
    """Match the live backing store's `QImage.Format` (e.g. `ARGB32_Premultiplied` on
    Android `QRhiBackingStore`, `RGB32` on offscreen) so `CompositionMode_Source` tile
    blits hit Qt's zero-conversion memcpy fast path instead of spawning 4-thread raster
    format conversion."""
    fmt = qimage_format(painter.device())
    if fmt is not None:
        return fmt
    return widget_backing_format(widget)


class DirectPaintClip(ABC):
    """Optional clip region intersecting a history row rect."""

    @abstractmethod
    def shown_rect(self, rect: QRect) -> QRect:
        ...

    @abstractmethod
    def intersected_rect(self, rect: QRect) -> DirectPaintClip:
        ...

    @abstractmethod
    def intersected_region(self, region: QRegion) -> DirectPaintClip:
        ...

    @abstractmethod
    def shown_and_multi(self, rect: QRect) -> tuple[QRect, QRegion | None]:
        ...

    @abstractmethod
    def frame_cache(self) -> tuple[QRect | None, QRegion | None]:
        ...

    @classmethod
    def from_optional(cls, value: QRegion | None) -> DirectPaintClip:
        return ABSENT_DIRECT_PAINT_CLIP if value is None else HeldDirectPaintClip(value)


@dataclass(frozen=True)
class AbsentDirectPaintClip(DirectPaintClip):
    """Absent `DirectPaintClip` carrying no value."""

    def shown_rect(self, rect: QRect) -> QRect:
        return rect

    def intersected_rect(self, rect: QRect) -> DirectPaintClip:
        return HeldDirectPaintClip(QRegion(rect))

    def intersected_region(self, region: QRegion) -> DirectPaintClip:
        return HeldDirectPaintClip(region)

    def shown_and_multi(self, rect: QRect) -> tuple[QRect, QRegion | None]:
        return rect, None

    def frame_cache(self) -> tuple[QRect | None, QRegion | None]:
        return None, None


ABSENT_DIRECT_PAINT_CLIP = AbsentDirectPaintClip()


@dataclass(frozen=True)
class HeldDirectPaintClip(DirectPaintClip):
    """Held `DirectPaintClip` carrying its present value."""

    value: QRegion

    def shown_rect(self, rect: QRect) -> QRect:
        return self.value.boundingRect().intersected(rect)

    def intersected_rect(self, rect: QRect) -> DirectPaintClip:
        return HeldDirectPaintClip(self.value.intersected(QRegion(rect)))

    def intersected_region(self, region: QRegion) -> DirectPaintClip:
        return HeldDirectPaintClip(self.value.intersected(region))

    def shown_and_multi(self, rect: QRect) -> tuple[QRect, QRegion | None]:
        multi = self.value if self.value.rectCount() > 1 else None
        return self.value.boundingRect().intersected(rect), multi

    def frame_cache(self) -> tuple[QRect | None, QRegion | None]:
        multi = self.value if self.value.rectCount() > 1 else None
        return self.value.boundingRect(), multi


class RowPictures(NativePresentation):
    """Drawn rows kept as pictures, the most recently painted last to go: the paint bytes
    Qt's histories retain (`NativePresentation.retained_paint_bytes`), within the app's one
    limit on retained prepared work (`PreparationRuntime.max_bytes`), so the rows around
    the reader scroll as pictures and neither a long history nor many open tabs hold a
    picture for every row. Textual retains its rows as the lines its worker finished; a
    row's pixels are what Qt has finished when its document is drawn."""

    _MAX_POOLED_BYTES = 24 * 1024 * 1024

    def __init__(self, limit: int) -> None:
        self.base_limit = limit
        self.limit = limit
        self._pixel_ratio = 1.0
        # By the row's document (a row still being prepared: its fragment key) and the
        # tile of it: (look, document, picture, weight). Holding the document keeps the one the
        # picture was drawn from alive, so its identity cannot pass to a new document.
        self.rows: OrderedDict = OrderedDict()
        self._by_document: dict[int, set[object]] = {}
        self.bytes = 0
        # Recycled evicted QImage buffers keyed by (width, height, format) so HiDPI multi-MB
        # tiles reuse already-faulted pages instead of hitting mmap/page-fault/munmap per tile.
        self._pool: dict[tuple[int, int, QImage.Format], list[QImage]] = {}
        self._pool_bytes = 0

    def acquire(self, width: int, height: int, img_format: QImage.Format) -> QImage:
        """Return a recycled `QImage` of exact `(width, height, img_format)` if pooled, else allocate."""
        bucket = self._pool.get((width, height, img_format))
        if bucket:
            picture = bucket.pop()
            self._pool_bytes -= width * height * 4
            return picture
        return QImage(width, height, img_format)

    def _recycle(self, picture: QImage, weight: int) -> None:
        if weight <= 0 or self._pool_bytes + weight > self._MAX_POOLED_BYTES:
            return
        key = (picture.width(), picture.height(), picture.format())
        self._pool.setdefault(key, []).append(picture)
        self._pool_bytes += weight

    def adapt_pixel_ratio(self, ratio: float) -> None:
        """Scale the tile byte budget for HiDPI displays (e.g. 2.625x–3x phones where each
        physical tile is 7–9x larger than at 1x) so scrolling back over recently viewed screens
        hits cached tiles instead of re-rasterizing synchronously."""
        if ratio == self._pixel_ratio or ratio <= 0.0:
            return
        self._pixel_ratio = ratio
        scale = min(4.0, max(1.0, ratio * ratio * 0.5))
        self.limit = max(self.base_limit, round(self.base_limit * scale))
        while self.bytes > self.limit and len(self.rows) > 1:
            evicted_key, evicted = self.rows.popitem(last=False)
            self._unindex_document(evicted[1], evicted_key)
            self.bytes -= evicted[3]
            self._recycle(evicted[2], evicted[3])

    @property
    def retained_paint_bytes(self) -> int:
        return self.bytes

    @staticmethod
    def weight(size: QSize) -> int:
        return size.width() * size.height() * 4

    def kept(self, key, look, document) -> QImage | None:
        entry = self.rows.get(key)
        if entry is None or entry[0] != look or entry[1] is not document:
            return None
        self.rows.move_to_end(key)
        return entry[2]

    def keep(self, key, look, document, picture: QImage) -> None:
        self.drop(key)
        weight = self.weight(picture.size())
        self.rows[key] = (look, document, picture, weight)
        if document is not None:
            self._by_document.setdefault(id(document), set()).add(key)
        self.bytes += weight
        while self.bytes > self.limit and len(self.rows) > 1:
            evicted_key, evicted = self.rows.popitem(last=False)
            self._unindex_document(evicted[1], evicted_key)
            self.bytes -= evicted[3]
            self._recycle(evicted[2], evicted[3])

    def _unindex_document(self, document: object, key: object) -> None:
        if document is None:
            return
        doc_id = id(document)
        keys = self._by_document.get(doc_id)
        if keys is not None:
            keys.discard(key)
            if not keys:
                del self._by_document[doc_id]

    def drop(self, key) -> None:
        entry = self.rows.pop(key, None)
        if entry is not None:
            self._unindex_document(entry[1], key)
            self.bytes -= entry[3]
            self._recycle(entry[2], entry[3])

    def drop_document(self, document: object) -> None:
        """Evict every cached tile drawn from `document` as soon as the document is superseded."""
        if document is None:
            return
        keys = self._by_document.pop(id(document), None)
        if not keys:
            return
        for key in keys:
            entry = self.rows.pop(key, None)
            if entry is not None:
                self.bytes -= entry[3]
                self._recycle(entry[2], entry[3])

    def drop_document_tiles(self, document: object, first: int, stop: int) -> None:
        """Pixel-only damage leaves every non-intersecting tile of this document warm."""
        for key in tuple(self._by_document.get(id(document), ())):
            if first <= key[1] < stop:
                self.drop(key)

    def drop_document_tiles_from(self, document: object, min_tile_y: int) -> None:
        """Evict only tiles at or below `min_tile_y` for an in-place status-patched document,
        keeping all unchanged body tiles above the footer warm in the cache."""
        if document is None:
            return
        keys = self._by_document.get(id(document))
        if not keys:
            return
        for key in tuple(keys):
            if key[1] >= min_tile_y:
                self.drop(key)

    def clear(self) -> None:
        self.rows.clear()
        self._by_document.clear()
        self.bytes = 0
        self._pool.clear()
        self._pool_bytes = 0
