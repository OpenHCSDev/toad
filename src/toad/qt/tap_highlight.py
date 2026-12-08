"""Live QTextDocument text-color inversion highlights for tapped links and message headers."""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass

from PySide6.QtCore import QRectF
from PySide6.QtGui import (
    QAbstractTextDocumentLayout,
    QColor,
    QPainter,
    QPalette,
    QTextCharFormat,
    QTextCursor,
    QTextDocument,
    QTextFormat,
    QTextTable,
)
from toad.client.tap_flash import TapFeedback


def _inverted_char_format(bg: QColor, fg: QColor, existing: QTextCharFormat) -> QTextCharFormat:
    """Invert foreground and background on one tapped character run."""
    fmt = QTextCharFormat(existing)
    ink = existing.foreground().color() if existing.hasProperty(QTextFormat.Property.ForegroundBrush) else fg
    if not ink.isValid() or ink == bg:
        ink = fg
    fmt.setForeground(bg)
    fmt.setBackground(ink)
    return fmt


def _href_selections(document: QTextDocument, href: str, bg: QColor, fg: QColor) -> list[QAbstractTextDocumentLayout.Selection]:
    """Build `PaintContext.selections` covering every character run in `document` with `anchorHref() == href`."""
    selections: list[QAbstractTextDocumentLayout.Selection] = []
    block = document.begin()
    while block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid() and frag.charFormat().anchorHref() == href:
                cursor = QTextCursor(document)
                cursor.setPosition(frag.position())
                cursor.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                sel = QAbstractTextDocumentLayout.Selection()
                sel.cursor = cursor
                sel.format = _inverted_char_format(bg, fg, frag.charFormat())
                selections.append(sel)
            it += 1
        block = block.next()
    return selections


def _divider_tables(document: QTextDocument) -> list[tuple[QTextTable, QColor]]:
    """Return every leading divider row `QTextTable` (1 row, 3 cols: `<hr> | title | <hr>`)
    and its rule colour at the top of `document`. Multi-line headers (title + wrapped title +
    timestamp) emit consecutive 3-column tables, so all of them flash together."""
    tables: list[tuple[QTextTable, QColor]] = []
    seen: set[int] = set()
    block = document.begin()
    while block.isValid():
        table = QTextCursor(block).currentTable()
        if table is None:
            if block.text().strip():
                break
            block = block.next()
            continue
        if table.rows() != 1 or table.columns() != 3:
            break
        left_blk = table.cellAt(0, 0).firstCursorPosition().block()
        right_blk = table.cellAt(0, 2).firstCursorPosition().block()
        hr_prop = QTextFormat.Property.BlockTrailingHorizontalRulerWidth
        if not (left_blk.blockFormat().hasProperty(hr_prop) and right_blk.blockFormat().hasProperty(hr_prop)):
            break
        tid = id(table)
        if tid not in seen:
            seen.add(tid)
            tables.append((table, left_blk.blockFormat().background().color()))
        block = block.next()
    return tables


def _header_selections(
    document: QTextDocument,
    bg: QColor,
    fg: QColor,
    tables: list[tuple[QTextTable, QColor]] | None = None,
) -> list[QAbstractTextDocumentLayout.Selection]:
    """Invert every text run across all leading message-header divider tables (or the first
    non-empty block when no divider table is present)."""
    selections: list[QAbstractTextDocumentLayout.Selection] = []
    divider_tables = _divider_tables(document) if tables is None else tables
    if divider_tables:
        for table, hr_color in divider_tables:
            ink = hr_color if hr_color.isValid() and hr_color != bg else fg
            cell = table.cellAt(0, 1)
            block = cell.firstCursorPosition().block()
            last = cell.lastCursorPosition().block()
            while block.isValid():
                it = block.begin()
                while not it.atEnd():
                    frag = it.fragment()
                    if frag.isValid() and frag.length() > 0:
                        cursor = QTextCursor(document)
                        cursor.setPosition(frag.position())
                        cursor.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                        sel = QAbstractTextDocumentLayout.Selection()
                        sel.cursor = cursor
                        fmt = QTextCharFormat(frag.charFormat())
                        fmt.setForeground(bg)
                        fmt.setBackground(ink)
                        sel.format = fmt
                        selections.append(sel)
                    it += 1
                if block == last:
                    break
                block = block.next()
        return selections
    block = document.begin()
    while block.isValid() and not block.text().strip():
        block = block.next()
    if block.isValid():
        it = block.begin()
        while not it.atEnd():
            frag = it.fragment()
            if frag.isValid() and frag.length() > 0:
                cursor = QTextCursor(document)
                cursor.setPosition(frag.position())
                cursor.setPosition(frag.position() + frag.length(), QTextCursor.MoveMode.KeepAnchor)
                sel = QAbstractTextDocumentLayout.Selection()
                sel.cursor = cursor
                sel.format = _inverted_char_format(bg, fg, frag.charFormat())
                selections.append(sel)
            it += 1
    return selections


class TapHighlight(TapFeedback, ABC):
    """What clickable text (or divider header + horizontal rules) is currently inverted in
    response to a tap."""

    def on_row(self, fragment) -> bool:
        """Whether the row drawing `fragment` shows this highlight."""
        return False

    def on_pinned(self, index: int, top_page) -> bool:
        """Whether line `index` of the header pinned for `top_page` shows this highlight."""
        return False

    def may_pin(self) -> bool:
        """Whether the pinned header can show this highlight at all."""
        return False

    def invalidate_in(self, window) -> None:
        """Repaint whichever surface of `window` shows this highlight (no-op for none)."""

    def selections(self, document: QTextDocument, bg: QColor, fg: QColor) -> list[QAbstractTextDocumentLayout.Selection]:
        return []

    def paint_document(
        self,
        painter: QPainter,
        document: QTextDocument,
        palette: QPalette,
        bg: QColor,
        fg: QColor,
        clip: QRectF | None = None,
    ) -> None:
        """Draw `document` with this tap highlight's inverted formatting."""
        context = QAbstractTextDocumentLayout.PaintContext()
        context.palette = palette
        if clip is not None:
            context.clip = clip
        context.selections = self.selections(document, bg, fg)
        document.documentLayout().draw(painter, context)


class NoTapHighlight(TapHighlight):
    """No active tap inversion."""


NO_TAP_HIGHLIGHT = NoTapHighlight()


class LinkTapHighlight(TapHighlight):
    """Shared base for inverting one tapped `<a href>` span in either a row or pinned header."""

    href: str

    def selections(self, document: QTextDocument, bg: QColor, fg: QColor) -> list[QAbstractTextDocumentLayout.Selection]:
        return _href_selections(document, self.href, bg, fg)


class PinnableTapHighlight(TapHighlight):
    """Tap highlight that may remain pinned on the sticky header."""

    def may_pin(self) -> bool:
        return True


@dataclass(frozen=True, slots=True)
class HeaderTapHighlight(PinnableTapHighlight):
    """Invert a tapped message's header divider — every wrapped header line and the flanking
    `<hr>` horizontal bars — wherever that header is drawn: its row, the pinned header, or
    first one and then the other when the tap's own collapse or expand moves it."""

    message: object
    """The message's source identity, which all its parts share."""

    def on_row(self, fragment) -> bool:
        return fragment.part_position.index == 0 and fragment.source_identity == self.message

    def on_pinned(self, index: int, top_page) -> bool:
        return top_page.message == self.message

    def invalidate_in(self, window) -> None:
        for row, fragment in enumerate(window.model_rows.fragments):
            if self.on_row(fragment):
                window.update_row(row)
        window.sticky_header.update()

    def selections(self, document: QTextDocument, bg: QColor, fg: QColor) -> list[QAbstractTextDocumentLayout.Selection]:
        return _header_selections(document, bg, fg)

    def paint_document(
        self,
        painter: QPainter,
        document: QTextDocument,
        palette: QPalette,
        bg: QColor,
        fg: QColor,
        clip: QRectF | None = None,
    ) -> None:
        tables = _divider_tables(document)
        layout = document.documentLayout()
        for table, hr_color in tables:
            ink = hr_color if hr_color.isValid() and hr_color != bg else fg
            painter.fillRect(layout.frameBoundingRect(table), ink)
        context = QAbstractTextDocumentLayout.PaintContext()
        context.palette = palette
        if clip is not None:
            context.clip = clip
        context.selections = _header_selections(document, bg, fg, tables)
        layout.draw(painter, context)
        for table, _hr_color in tables:
            for col in (0, 2):
                brect = layout.blockBoundingRect(table.cellAt(0, col).firstCursorPosition().block())
                if brect.width() > 0:
                    painter.fillRect(QRectF(brect.left(), brect.center().y() - 0.5, brect.width(), 1.5), bg)


class RowTapTarget(TapHighlight):
    """Tap target located on an in-flow history row."""

    key: object

    def on_row(self, fragment) -> bool:
        return fragment.key == self.key

    def invalidate_in(self, window) -> None:
        row = window.model_rows.row_of(self.key)
        if row >= 0:
            window.update_row(row)


class PinnedTapTarget(PinnableTapHighlight):
    """Tap target located on a pinned sticky header."""

    index: int

    def on_pinned(self, index: int, top_page) -> bool:
        return index == self.index

    def invalidate_in(self, window) -> None:
        window.sticky_header.update()


@dataclass(frozen=True, slots=True)
class RowLinkTapHighlight(RowTapTarget, LinkTapHighlight):
    """Invert the tapped `<a href>` text span inside one history row."""

    key: object
    href: str


@dataclass(frozen=True, slots=True)
class PinnedLinkTapHighlight(PinnedTapTarget, LinkTapHighlight):
    """Invert the tapped `<a href>` text span inside a pinned sticky header."""

    index: int
    href: str
