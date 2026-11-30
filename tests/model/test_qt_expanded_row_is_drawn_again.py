"""Qt-facing: a row collapsed and opened again is drawn from the document of how it is shown now. The same
fragment object drew its other look's document, so an expanded message's parts were blank (2026-11-30)."""

import inspect
import os
from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtCore import QRect
from PySide6.QtGui import QPainter, QPixmap, QTextDocument
from PySide6.QtWidgets import QApplication

from toad.client.fragments import Shown
from toad.markdown_links import LinkContext, ReferenceContext
from toad.patch import DiffSettings
from toad.qt.history import HistoryRowDelegate, RowPictures
from toad.qt.lines import QtLineRenderer
from toad.qt.theme import current_scheme


def test_a_row_is_drawn_as_it_is_shown_now_each_time_it_is_toggled():
    application = QApplication.instance() or QApplication([])
    references = [member for member in ReferenceContext.__subclasses__() if not inspect.isabstract(member)][0]
    renderer = QtLineRenderer(current_scheme(os.environ), LinkContext(Path("."), references()), DiffSettings())
    delegate = HistoryRowDelegate(renderer, RowPictures(1024 * 1024), MagicMock())
    documents = {collapsed: QTextDocument("" if collapsed else "the expanded text") for collapsed in (False, True)}
    delegate.final_document_for = lambda fragment, _font, _width: documents[fragment.shown.collapsed]
    drawn = []
    delegate._paint_tile_document = lambda _painter, _palette, document, *_tile: drawn.append(document.toPlainText())
    part = MagicMock(key="part-3", has_blocks=True, row_text="", revision=0)
    surface = QPixmap(200, 60)
    for collapsed in (False, True, False):
        part.shown = Shown(collapsed=collapsed)
        delegate.pictures = RowPictures(1024 * 1024)
        painter = QPainter(surface)
        delegate.paint_pictures(painter, part, QRect(0, 0, 200, 60), None)
        painter.end()
    assert drawn == ["the expanded text", "", "the expanded text"]
    application.processEvents()
