"""Disclosure delegate, disclosure-capable tree base, and scrollbar styling for Qt sidebar trees."""

from __future__ import annotations

from PySide6.QtCore import QPersistentModelIndex, QPoint, QPointF, QRect, QSize, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPolygonF
from PySide6.QtWidgets import (
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTreeWidget,
    QTreeWidgetItem,
    QWidget,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from toad.client import platform as toad_platform
from toad.client.sidebar_lines import RowTree, TreeDisclosure
from toad.client.theme_tones import ScrollbarTones
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap, scaled_px


def _scrollbar_qss(
    renderer: QtLineRenderer,
    *,
    selector: str = "QScrollBar",
    scale: int = 100,
    fixed_thickness: bool = True,
) -> str:
    """Shared scrollbar stylesheet matching Textual's `$scrollbar-*` tokens across Qt."""
    track = renderer.theme(ScrollbarTones.track_colour)
    thumb = renderer.theme(ScrollbarTones.thumb_colour)
    hover = renderer.theme(ScrollbarTones.hover_colour)
    active = renderer.theme(ScrollbarTones.active_colour)
    min_thumb = scaled_px(24, scale)
    size_qss = ""
    if fixed_thickness:
        thick = scaled_px(12, scale)
        size_qss = (
            f"{selector}:vertical {{ width: {thick}px; }}"
            f"{selector}:horizontal {{ height: {thick}px; }}"
        )
    modality = toad_platform.host.input_modality
    return (
        f"{selector}:vertical, {selector}:horizontal {{"
        f" background-color: {track}; border: none; margin: 0px; }}"
        + size_qss
        + f"{selector}::handle:vertical, {selector}::handle:horizontal {{"
        f" background-color: {thumb}; border: none; border-radius: 0px;"
        f" min-width: {min_thumb}px; min-height: {min_thumb}px; }}"
        + modality.hover_rule(
            f"{selector}::handle:vertical:hover, {selector}::handle:horizontal:hover {{"
            f" background-color: {hover}; }}"
        )
        + f"{selector}::handle:vertical:pressed, {selector}::handle:horizontal:pressed {{"
        f" background-color: {active}; }}"
        f"{selector}::add-line:vertical, {selector}::sub-line:vertical,"
        f"{selector}::add-line:horizontal, {selector}::sub-line:horizontal {{"
        f" width: 0px; height: 0px; background-color: {track}; border: none; }}"
        f"{selector}::add-page:vertical, {selector}::sub-page:vertical,"
        f"{selector}::add-page:horizontal, {selector}::sub-page:horizontal {{"
        f" background-color: {track}; border: none; }}"
        f"QAbstractScrollArea::corner {{ background-color: {track}; }}"
    )


class QtDisclosureDelegate(TreeDisclosure, QStyledItemDelegate, metaclass=PyQtWidgetMeta):
    """Paints the shared expand/collapse button on the left of expandable rows and offsets
    their text past the button, so `QtDisclosureTree` disables `rootIsDecorated` and keeps
    child rows from indenting further in than their parent's collapse button."""

    def __init__(self, tree: QtDisclosureTree) -> None:
        super().__init__(tree)
        self._tree = tree

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:
        item = self._tree.itemFromIndex(index)
        if item is None or not self._tree.item_has_disclosure(item):
            super().paint(painter, option, index)
            return
        gutter = self._tree.disclosure_gutter()
        opt = QStyleOptionViewItem(option)
        opt.rect = QRect(
            option.rect.left() + gutter,
            option.rect.top(),
            max(1, option.rect.width() - gutter),
            option.rect.height(),
        )
        super().paint(painter, opt, index)
        self._tree.paint_disclosure_button(
            painter,
            self._tree.disclosure_button_rect(option.rect),
            expanded=item.isExpanded(),
            hovered=self._tree.is_disclosure_hovered(index),
        )

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:
        size = super().sizeHint(option, index)
        item = self._tree.itemFromIndex(index)
        min_h = max(self._tree.fontMetrics().height() + 8, 24)
        extra = self._tree.disclosure_gutter() if item is not None and self._tree.item_has_disclosure(item) else 0
        return QSize(size.width() + extra, max(size.height(), min_h))


class QtDisclosureTree(RowTree, QTreeWidget, metaclass=PyQtWidgetMeta):
    """Shared Qt tree owner of the `TreeDisclosure` / `RowTree` layout:
    - disables Qt's `rootIsDecorated` double-indent so child rows indent by `member_indent`
      (<= `disclosure_cells`), never further in than their parent's collapse button;
    - paints a larger, distinctly toned expand/collapse button on expandable rows;
    - toggles expansion on a press-release inside that button without activating the row."""

    _cached_char_width: tuple[QFont, int, int] | None = None
    _cached_disclosure_gutter: int = 0

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setHeaderHidden(True)
        self.setRootIsDecorated(False)
        self.setExpandsOnDoubleClick(False)
        self.setIndentation(self.member_indent * self.char_width())
        self._cached_disclosure_gutter = self.disclosure_button_width() + UiGap.tight
        self._disclosure_surface = QColor("#475020")
        self._disclosure_hover = QColor("#5c6825")
        self._disclosure_ink = QColor("#c3c3c3")
        self._pressed_disclosure = QPersistentModelIndex()
        self._hovered_disclosure = QPersistentModelIndex()
        self._disclosure_active_item: QTreeWidgetItem | None = None
        self._hover_tracks_disclosure = toad_platform.host.input_modality.hover_highlights
        if self._hover_tracks_disclosure:
            self.setMouseTracking(True)
        self.setItemDelegateForColumn(0, QtDisclosureDelegate(self))

    def _font_cell_metrics(self) -> tuple[int, int]:
        font = self.font()
        cached = self._cached_char_width
        if cached is not None and cached[0] == font:
            return cached[1], cached[2]
        metrics = self.fontMetrics()
        width = max(1, metrics.averageCharWidth())
        height = metrics.height()
        self._cached_char_width = (QFont(font), width, height)
        return width, height

    def char_width(self) -> int:
        return self._font_cell_metrics()[0]

    def disclosure_button_width(self) -> int:
        cell, height = self._font_cell_metrics()
        return max(self.disclosure_cells * cell, height + 4)

    def disclosure_gutter(self) -> int:
        if self._cached_disclosure_gutter > 0 and self._cached_char_width is not None and self._cached_char_width[0] == self.font():
            return self._cached_disclosure_gutter
        gutter = self.disclosure_button_width() + UiGap.tight
        self._cached_disclosure_gutter = gutter
        return gutter

    def disclosure_button_rect(self, item_rect: QRect) -> QRect:
        width = self.disclosure_button_width() - 2
        height = max(14, item_rect.height() - 4)
        return QRect(item_rect.left() + 1, item_rect.top() + 2, width, height)

    def item_has_disclosure(self, item: QTreeWidgetItem) -> bool:
        return (
            item.childCount() > 0
            or item.childIndicatorPolicy() == QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator
        )

    def is_disclosure_hovered(self, index) -> bool:
        return (
            (self._hovered_disclosure.isValid() and self._hovered_disclosure == index)
            or (self._pressed_disclosure.isValid() and self._pressed_disclosure == index)
        )

    def sync_disclosure_colours(self, renderer: QtLineRenderer) -> None:
        self._disclosure_surface = QColor(renderer.theme(self.disclosure_surface_tone))
        self._disclosure_hover = QColor(renderer.theme(self.disclosure_hover_tone))
        self._disclosure_ink = QColor(renderer.theme(self.disclosure_ink_colour))
        self._cached_char_width = None
        self._cached_disclosure_gutter = 0
        self.setIndentation(self.member_indent * self.char_width())
        self._cached_disclosure_gutter = self.disclosure_button_width() + UiGap.tight
        self.viewport().update()

    def paint_disclosure_button(
        self,
        painter: QPainter,
        button_rect: QRect,
        *,
        expanded: bool,
        hovered: bool = False,
    ) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._disclosure_hover if hovered else self._disclosure_surface)
        painter.drawRoundedRect(button_rect, 3.0, 3.0)
        cx = button_rect.left() + button_rect.width() / 2.0
        cy = button_rect.top() + button_rect.height() / 2.0
        size = max(4.5, min(button_rect.width(), button_rect.height()) * 0.27)
        if expanded:
            triangle = QPolygonF([
                QPointF(cx - size, cy - size * 0.6),
                QPointF(cx + size, cy - size * 0.6),
                QPointF(cx, cy + size * 0.8),
            ])
        else:
            triangle = QPolygonF([
                QPointF(cx - size * 0.6, cy - size),
                QPointF(cx + size * 0.8, cy),
                QPointF(cx - size * 0.6, cy + size),
            ])
        painter.setBrush(self._disclosure_ink)
        painter.drawPolygon(triangle)
        painter.restore()

    def _disclosure_index_at(self, pos: QPoint):
        index = self.indexAt(pos)
        if not index.isValid():
            return None
        item = self.itemFromIndex(index)
        if item is None or not self.item_has_disclosure(item):
            return None
        rect = self.visualRect(index)
        if rect.left() <= pos.x() < rect.left() + self.disclosure_gutter():
            return index
        return None

    def _sync_active_disclosure_item(self) -> None:
        if self._pressed_disclosure.isValid():
            self._disclosure_active_item = self.itemFromIndex(self._pressed_disclosure)
        elif self._hovered_disclosure.isValid():
            self._disclosure_active_item = self.itemFromIndex(self._hovered_disclosure)
        else:
            self._disclosure_active_item = None

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._disclosure_index_at(event.position().toPoint())
            if hit is not None:
                self._pressed_disclosure = QPersistentModelIndex(hit)
                self._sync_active_disclosure_item()
                self.viewport().update(self.visualRect(hit))
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton and self._pressed_disclosure.isValid():
            pressed = self._pressed_disclosure
            self._pressed_disclosure = QPersistentModelIndex()
            self._sync_active_disclosure_item()
            item = self.itemFromIndex(pressed)
            hit = self._disclosure_index_at(event.position().toPoint())
            if item is not None:
                if hit is not None and hit == pressed:
                    item.toggle_disclosure()
                self.viewport().update(self.visualRect(pressed))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            hit = self._disclosure_index_at(event.position().toPoint())
            if hit is not None:
                item = self.itemFromIndex(hit)
                if item is not None:
                    item.toggle_disclosure()
                event.accept()
                return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._hover_tracks_disclosure:
            hit = self._disclosure_index_at(event.position().toPoint())
            next_hover = QPersistentModelIndex(hit) if hit is not None else QPersistentModelIndex()
            if next_hover != self._hovered_disclosure:
                previous = self._hovered_disclosure
                self._hovered_disclosure = next_hover
                self._sync_active_disclosure_item()
                if previous.isValid():
                    self.viewport().update(self.visualRect(previous))
                if next_hover.isValid():
                    self.viewport().update(self.visualRect(next_hover))
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        if self._hovered_disclosure.isValid():
            previous = self._hovered_disclosure
            self._hovered_disclosure = QPersistentModelIndex()
            self._sync_active_disclosure_item()
            self.viewport().update(self.visualRect(previous))
        super().leaveEvent(event)
