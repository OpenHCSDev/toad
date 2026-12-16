"""Native live objects inside the history's existing text documents."""

from __future__ import annotations

from collections.abc import Callable

from agent_comms.messaging.surface_provider import CommsSurfaceProvider
from live_surfaces.projection import SurfaceRepaint
from live_surfaces.rich_surface import RichSurface
from live_surfaces.subscriptions import SurfaceReaderScope
from live_surfaces.surface import TextSurface
from live_surfaces.viewport import SurfaceViewport
from PySide6.QtCore import QMetaObject, QObject, QPointF, QRectF, QSizeF, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QPainter,
    QPyTextObject,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextLayout,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.qt.lines import QtLineRenderer
from toad.qt.surface_rows import QtSurfaceRows


class QtSurfaceObject(SurfaceViewport, QtSurfaceRows, QPyTextObject, metaclass=PyQtWidgetMeta):
    """One borrowed surface; Qt reserves its geometry and clips its native painting."""

    changed = Signal(int, int)

    def __init__(self, document: QtSurfaceDocument, surface: TextSurface,
                 renderer: QtLineRenderer, position: int) -> None:
        super().__init__(document)
        self.document = document
        self.surface = surface
        self.renderer = renderer
        self.cursor = QTextCursor(document)
        self.cursor.setPosition(position)
        self.cursor.setKeepPositionOnInsert(True)
        self._paint_rect = QRectF()
        self._row_count = self.visible_rows
        self._layouts: dict[int, tuple[tuple[object, ...], QTextLayout]] = {}
        self.changed.connect(self._surface_changed)

    def intrinsicSize(self, document: QTextDocument, position: int,
                      text_format: QTextFormat) -> QSizeF:  # noqa: N802 - Qt virtual
        metrics = self.document.font_metrics()
        return QSizeF(max(1, document.textWidth() - 2 * document.documentMargin()),
                      self.visible_rows * max(1, metrics.height()))

    def drawObject(self, painter: QPainter, rect: QRectF, document: QTextDocument,
                   position: int, text_format: QTextFormat) -> None:  # noqa: N802 - Qt virtual
        self._paint_rect = QRectF(rect)
        clip = rect.intersected(painter.clipBoundingRect()) if painter.hasClipping() else rect
        metrics = QFontMetrics(document.defaultFont(), painter.device())
        origin = rect.topLeft() - QPointF(0, self.first_row * max(1, metrics.height()))
        self._layouts = self.paint_surface(
            painter, self.surface, document.defaultFont(), origin,
            clip.toAlignedRect(), self._layouts,
        )

    def contains(self, point: QPointF) -> bool:
        return self._paint_rect.contains(point)

    def repaint_all(self) -> None:
        self.changed.emit(self.first_row, self.first_row + self.visible_rows)

    def repaint_rows(self, start: int, stop: int) -> None:
        first, end = max(0, start), min(stop, self.surface.row_count)
        if first < end:
            self.changed.emit(first, end)

    def _surface_changed(self, start: int, stop: int) -> None:
        count = self.visible_rows
        geometry_changed = count != self._row_count
        self._row_count = count
        start = max(start, self.first_row) - self.first_row
        stop = min(stop, self.first_row + count) - self.first_row
        if not geometry_changed and start >= stop:
            return
        if geometry_changed:
            self.document.markContentsDirty(self.cursor.position(), 1)
        rect = self._paint_rect
        if rect.isEmpty() or geometry_changed:
            rect = self.document.documentLayout().blockBoundingRect(self.cursor.block())
        else:
            line_height = max(1, self.document.font_metrics().height())
            rect = QRectF(rect.x(), rect.y() + start * line_height,
                          rect.width(), (stop - start) * line_height)
        self.document.surface_changed.emit(rect, geometry_changed)

    def retire(self) -> None:
        self.changed.disconnect(self._surface_changed)
        self._layouts.clear()


class QtSurfaceDocument(QTextDocument, SurfaceReaderScope[SurfaceRepaint]):
    """The cached history document also owns its borrowed inline readers."""

    surface_changed = Signal(QRectF, bool)

    def __init__(self) -> None:
        super().__init__()
        self._surface_objects: list[QtSurfaceObject] = []
        self._row_updates = QMetaObject.Connection()
        self._accent_bars: tuple[tuple[float, float, QColor], ...] = ()
        self._accent_bars_key: tuple[float, int] = (-1.0, -1)

    def font_metrics(self) -> QFontMetrics:
        """Font metrics bound to this document's default font and layout paint device."""
        return QFontMetrics(self.defaultFont(), self.documentLayout().paintDevice())

    def accent_bars(self) -> tuple[tuple[float, float, QColor], ...]:
        """Vertical `(top, bottom, colour)` bands for barred blocks encoded via `-qt-user-state`
        by `QtLineRenderer.barred`, cached per `(textWidth(), revision())` so tile painting
        never wraps message bodies in a `QTextTable`."""
        key = (self.textWidth(), self.revision())
        if key == self._accent_bars_key:
            return self._accent_bars
        layout = self.documentLayout()
        bands: list[tuple[float, float, QColor]] = []
        active = 0
        top = 0.0
        bottom = 0.0
        block = self.begin()
        while block.isValid():
            state = block.userState()
            if state > 0:
                rect = layout.blockBoundingRect(block)
                if active and active != state:
                    bands.append((top, bottom, QColor(active - 1)))
                    top, bottom = rect.top(), rect.bottom()
                    active = state
                elif not active:
                    top, bottom = rect.top(), rect.bottom()
                    active = state
                else:
                    bottom = max(bottom, rect.bottom())
            elif state == 0:
                if active:
                    bands.append((top, bottom, QColor(active - 1)))
                    active = 0
            elif active:
                bottom = max(bottom, layout.blockBoundingRect(block).bottom())
            block = block.next()
        if active:
            bands.append((top, bottom, QColor(active - 1)))
        self._accent_bars = tuple(bands)
        self._accent_bars_key = key
        return self._accent_bars

    def paint_accent_bars(self, painter: QPainter, clip: QRectF) -> None:
        """Paint the 3 px left accent stripes intersecting `clip`."""
        bars = self.accent_bars()
        if not bars:
            return
        clip_top = clip.top()
        clip_bottom = clip.bottom()
        for top, bottom, color in bars:
            if bottom <= clip_top or top >= clip_bottom:
                continue
            painter.fillRect(QRectF(0.0, top, 3.0, bottom - top), color)

    def observe_surface_changes(self, callback: Callable[[QRectF, bool], None]) -> None:
        """Re-keying a cached document replaces its notification, not its readers."""
        QObject.disconnect(self._row_updates)
        self._row_updates = self.surface_changed.connect(callback)

    def append_surface(
        self, surface: TextSurface, renderer: QtLineRenderer, *,
        reader_factory: Callable[..., QtSurfaceObject] = QtSurfaceObject,
    ) -> QtSurfaceObject:
        cursor = QTextCursor(self)
        cursor.movePosition(QTextCursor.MoveOperation.End)
        if not self.isEmpty():
            cursor.insertBlock()
        object_type = int(QTextFormat.ObjectTypes.UserObject) + len(self._surface_objects)
        reader = reader_factory(self, surface, renderer, cursor.position())
        self.documentLayout().registerHandler(object_type, reader)
        self._surface_objects.append(reader)
        text_format = QTextCharFormat()
        text_format.setObjectType(object_type)
        cursor.insertText("\ufffc", text_format)
        self.surface_changed.emit(self.documentLayout().blockBoundingRect(cursor.block()), True)
        return reader

    def append_rich_surface(
        self, surface: RichSurface, renderer: QtLineRenderer, *,
        reader_factory: Callable[..., QtSurfaceObject] = QtSurfaceObject,
    ) -> QtSurfaceObject:
        reader = self.append_surface(surface, renderer, reader_factory=reader_factory)
        surface.subscribe(reader)
        self.track_surface_reader(surface, reader)
        return reader

    def append_provider(self, provider: CommsSurfaceProvider) -> QtSurfaceObject:
        """Message documents supply the live client's observation context."""
        raise RuntimeError("a message surface needs its history's client context")

    def surface_at(self, point: QPointF) -> QtSurfaceObject | None:
        """A native input hit uses the same document-coordinate rectangle Qt painted."""
        return next((reader for reader in self._surface_objects if reader.contains(point)), None)

    def refresh_surfaces(self) -> None:
        for reader in self._surface_objects:
            reader.repaint_all()

    def retire_surfaces(self) -> None:
        """Eviction releases only this document's readers, never their resources."""
        QObject.disconnect(self._row_updates)
        self.release_surface_readers()
        for index, reader in enumerate(self._surface_objects):
            self.documentLayout().unregisterHandler(int(QTextFormat.ObjectTypes.UserObject) + index, reader)
            reader.retire()
        # QObject parenting owns native destruction; retirement only releases readers.
        self._surface_objects.clear()
