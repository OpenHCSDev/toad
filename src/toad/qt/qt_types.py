"""Shared Qt async type aliases and single-owner PySide6 foreign-type boundary helpers."""

from __future__ import annotations

import asyncio

from PySide6.QtGui import QImage
from PySide6.QtWidgets import QWidget

UnitTask = asyncio.Task[None]
UnitFuture = asyncio.Future[None]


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
