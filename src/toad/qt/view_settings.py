"""A Qt conversation view's reactions to its settings, over the shared capabilities.

`ConversationView` and `QtThreadView` inherit `QtViewSettings`: a changed setting's `Effect`
reaches this view's widgets of a capability (`settings_widgets`), and the view itself is a
`LayoutFollower` laying its conversation out in the settings' column (`Column`),
read through the view's own configuration, so a per-view override repaints the view at once.
"""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget

from toad.client.view_layout import Column, LayoutFollower
from toad.qt.overlay_scrollbar import OverlayScrollBar
from toad.sourced_state import SourcedState


def capability_widgets(root: QWidget, widget_type: type) -> list:
    """``root`` and its descendants that compose ``widget_type`` (an `Effect`'s capability)."""
    return [widget for widget in (root, *root.findChildren(QWidget)) if isinstance(widget, widget_type)]


class QtViewSettings(LayoutFollower, Column):
    """The view's settings scope as an `Effect` sees it, and its column layout."""

    read_configuration_state: SourcedState
    _applied_layout_key: tuple | None = None

    @property
    def settings(self):
        return self.read_configuration_state.fields

    def settings_widgets(self, widget_type):
        return capability_widgets(self, widget_type)

    def apply_layout_preferences(self, *, force: bool = False) -> None:
        """The conversation takes the column's width (all of it with the column off), set
        where the column alignment puts it; the transcript's scrollbar takes the setting's
        cells beside the text, and draws its `overlay` cells over the text while it moves."""
        ui = self.settings.ui
        cell = self.fontMetrics().averageCharWidth()
        width = self.width()
        cells = self.column_cells(ui)
        native_width = self.scrollbar_cells(ui) * cell
        overlay_width = ui.scrollbar.overlay * cell
        layout_key = (width, cell, cells, ui.column_alignment, native_width, overlay_width)
        if not force and self._applied_layout_key == layout_key:
            return
        self._applied_layout_key = layout_key
        column = width if cells is None else min(width, cells * cell)
        left = self.column_offset(ui.column_alignment, width - column)
        margins = self.layout().contentsMargins()
        target_margins = (left, margins.top(), width - column - left, margins.bottom())
        if (margins.left(), margins.top(), margins.right(), margins.bottom()) != target_margins:
            self.layout().setContentsMargins(*target_margins)
        bar = self.messages.verticalScrollBar()
        if native_width > 0:
            # Its column is always there, as Textual's `scrollbar_gutter: stable`: rows that all
            # fit hid it, and a message expanding into it changed every row's width, which drops
            # each one's layout, document and pictures.
            if self.messages.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOn:
                self.messages.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOn)
            if bar.width() != native_width or bar.minimumWidth() != native_width:
                bar.setFixedWidth(native_width)
        else:
            # Hide the native scrollbar via policy instead of leaving a 0px visible QScrollBar
            # firing Qt style-animation timers (~120/sec) on every scroll value change.
            if self.messages.verticalScrollBarPolicy() != Qt.ScrollBarPolicy.ScrollBarAlwaysOff:
                self.messages.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.messages._overlay_scrollbar = OverlayScrollBar.follow(
            self.messages, self.messages.animation_clock, self.messages.rows.app_renderer,
            overlay_width, watch_geometry=False)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        width = self.width()
        cell = self.fontMetrics().averageCharWidth()
        applied = self._applied_layout_key
        if applied is None or applied[:2] != (width, cell):
            self.apply_layout_preferences()
            self.messages.apply_buffer_viewports()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        # A page laid out while another tab shows takes its column when it is shown.
        if self.isVisible():
            self.apply_layout_preferences()
