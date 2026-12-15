"""Shared capability lookup for Qt settings effects."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget


def capability_widgets(root: QWidget, widget_type: type) -> list:
    """``root`` and its descendants that compose ``widget_type`` (an `Effect`'s capability)."""
    return [widget for widget in (root, *root.findChildren(QWidget)) if isinstance(widget, widget_type)]
