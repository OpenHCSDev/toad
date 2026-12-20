"""Single-owner PySide6 foreign-type boundary and layout/timer builders."""

from __future__ import annotations

from typing import Any

from collections.abc import Callable, Iterable

from PySide6.QtCore import QObject, QRect, QRectF, QTimer, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLayout,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)

from metaclass_registry.declared_family import DeclaredFamily, FamilyMeta, ModuleMembers
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from toad.thread_sidebar_declarations import ThreadSidebarPanelBody


class QtThreadSidebarPanelBody(ThreadSidebarPanelBody, QWidget):
    """Composes ThreadSidebarPanelBody, QWidget."""


class QtDeclaredFamilyMeta(FamilyMeta, PyQtWidgetMeta):
    """Composes PyQtWidgetMeta and FamilyMeta for Qt widget declared families."""


class DeferredSidebarPanel(
    ModuleMembers,
    DeclaredFamily,
    affix="DeferredSidebarPanel",
    metaclass=QtDeclaredFamilyMeta,
    discovery_package="toad.qt",
):
    """Right-sidebar panel factories loaded one module at a time when first opened."""

    @classmethod
    def create_widget(cls, pane) -> QWidget:
        factory: Any = cls
        return factory(pane.app, pane)

    @classmethod
    def bind_panel(cls, panel: QWidget, pane) -> None:
        panel.bind(pane._view)

    @classmethod
    def build(cls, pane) -> QWidget:
        panel = cls.create_widget(pane)
        panel.setVisible(False)
        cls.bind_panel(panel, pane)
        return panel


def populate_list_widget(
    widget: QListWidget,
    rows: Iterable[tuple[str, object, str]],
    *,
    role: int = int(Qt.ItemDataRole.UserRole),
    selected_row: int = 0,
    block_signals: bool = False,
) -> None:
    """Replace ``widget``'s rows from ``(label, data, tooltip)`` tuples and select ``selected_row``."""
    if block_signals:
        widget.blockSignals(True)
    try:
        widget.clear()
        for label, data, tooltip in rows:
            item = QListWidgetItem(label)
            item.setData(role, data)
            if tooltip:
                item.setToolTip(tooltip)
            widget.addItem(item)
        if widget.count():
            widget.setCurrentRow(min(max(selected_row, 0), widget.count() - 1))
    finally:
        if block_signals:
            widget.blockSignals(False)


def as_qwidget(value: object) -> QWidget | None:
    """Decode a foreign Qt object into a `QWidget` at one boundary."""
    return value if isinstance(value, QWidget) else None


def as_qimage(value: object) -> QImage | None:
    """Decode a foreign Qt paint device or clipboard payload into a `QImage` at one boundary."""
    return value if isinstance(value, QImage) else None


def qimage_format(device: object) -> QImage.Format | None:
    """Return the valid `QImage.Format` of a Qt paint device, or `None` if it is not a valid `QImage`."""
    image = as_qimage(device)
    if image is not None and image.format() != QImage.Format.Format_Invalid:
        return image.format()
    return None


def vbox(
    parent: QWidget | None = None,
    *,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 0,
) -> QVBoxLayout:
    """Build a `QVBoxLayout` with explicit contents margins and item spacing."""
    layout = QVBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def hbox(
    parent: QWidget | None = None,
    *,
    margins: tuple[int, int, int, int] = (0, 0, 0, 0),
    spacing: int = 0,
) -> QHBoxLayout:
    """Build an `QHBoxLayout` with explicit contents margins and item spacing."""
    layout = QHBoxLayout(parent)
    layout.setContentsMargins(*margins)
    layout.setSpacing(spacing)
    return layout


def visible_layout_widgets(layout: QLayout, *, exclude: tuple[QWidget, ...] = ()) -> tuple[QWidget, ...]:
    """Non-hidden child widgets currently owned by ``layout``, skipping ``exclude``."""
    return tuple(
        widget
        for index in range(layout.count())
        if (item := layout.itemAt(index)) is not None
        and (widget := item.widget()) is not None
        and not widget.isHidden()
        and widget not in exclude
    )


def single_shot_timer(
    slot: Callable[[], object],
    interval_ms: int = 0,
    parent: QObject | None = None,
) -> QTimer:
    """Build a single-shot `QTimer` wired to `slot` with `interval_ms`."""
    timer = QTimer(parent)
    timer.setSingleShot(True)
    timer.setInterval(interval_ms)
    timer.timeout.connect(slot)
    return timer


def paint_rounded_rect(
    painter: QPainter,
    rect: QRect | QRectF,
    radius: float,
    brush: QBrush | QColor,
    pen: QPen | Qt.PenStyle = Qt.PenStyle.NoPen,
) -> None:
    """Draw an antialiased rounded rectangle with ``brush`` and ``pen``."""
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(pen)
    painter.setBrush(brush)
    painter.drawRoundedRect(rect, radius, radius)


def wrapped_label(text: str = "", parent: QWidget | None = None) -> QLabel:
    """Build a word-wrapping `QLabel` with optional initial `text` and `parent`."""
    label = QLabel(text, parent)
    label.setWordWrap(True)
    return label


class QtShownOnce:
    """Run ``on_first_show`` once on the widget's first ``showEvent``.

    Pure Python mixin (never inherits `QWidget`): inheriting `QWidget` before a
    deeper C++ Shiboken base (`QDialog`, `QScrollArea`) leaves the C++ object
    uninitialized (`SIGSEGV` in `QWidget::setParent`)."""

    _shown_once: bool = False

    def showEvent(self, event) -> None:
        super().showEvent(event)  # type: ignore[misc]
        if not self._shown_once:
            self._shown_once = True
            self.on_first_show()

    def on_first_show(self) -> None:
        pass
