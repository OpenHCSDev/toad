from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import NamedTuple

import rich.repr
from rich.style import Style
from rich.text import Span, Text


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ScrollMargin:
    """Margins at the top and bottom of a window that won't scroll."""

    top: int | None = None
    """Margin at the top (in lines), or `None` for no scroll margin set."""
    bottom: int | None = None
    """Margin at the bottom (in lines), or `None` for no scroll margin set."""

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.top
        yield self.bottom

    def get_line_range(self, height: int) -> tuple[int, int]:
        """Get the scrollable line range (inclusive).

        Args:
            height: terminal height.

        Returns:
            A tuple of the (exclusive) top and bottom line numbers that scroll.
        """
        return (
            self.top or 0,
            height - 1 if self.bottom is None else self.bottom,
        )


class LineFold(NamedTuple):
    """A line from the terminal, folded for presentation."""

    line_no: int
    """The (unfolded) line number."""

    line_offset: int
    """The index of the folded line."""

    offset: int
    """The offset within the original line."""

    content: Text
    """The content."""

    updates: int = 0
    """Integer that increments on update."""


@dataclass
class LineRecord:
    """A single line in the terminal."""

    content: Text
    """The content."""

    style: Style = Style.null()
    """The style for the remaining line."""

    folds: list[LineFold] = field(default_factory=list)
    """Line "folds" for wrapped lines."""

    updates: int = 0
    """An integer used for caching."""

    def __post_init__(self) -> None:
        self.replace_content(self.content)

    def replace_content(self, content: Text) -> None:
        """Own mutable text and its span list, even when copying another line."""
        self.content = content.copy()

    def simplify(self) -> None:
        """Coalesce adjacent equal spans on this original line resource."""
        spans: list[Span] = []
        for span in self.content.spans:
            if spans and spans[-1].end == span.start and spans[-1].style == span.style:
                previous = spans[-1]
                spans[-1] = Span(previous.start, span.end, span.style)
            else:
                spans.append(span)
        self.content.spans = spans


class BufferRepaint(ABC):
    """How a view repaints one buffer's band."""

    @abstractmethod
    def whole(self) -> None:
        """Repaint the buffer's whole band."""

    @abstractmethod
    def lines(self, line_numbers: set[int]) -> None:
        """Repaint these folded lines of the buffer, where they are in view."""


class TerminalRepaint(ABC):
    """How a view repaints a terminal's damage."""

    @abstractmethod
    def repaint_all(self) -> None:
        """Repaint the whole view."""

    @abstractmethod
    def buffer_repaints(self) -> tuple[BufferRepaint, BufferRepaint]:
        """The scrollback's and the alternate buffer's bands, in that order."""


class BufferDamage(ABC):
    """What writes changed in one buffer: all of it, or some of its folded lines."""

    @abstractmethod
    def record(self, line_numbers: Iterable[int]) -> None:
        """Add changed folded lines."""

    @abstractmethod
    def changes_anything(self) -> bool: ...

    @abstractmethod
    def repaint(self, band: BufferRepaint) -> None: ...

    @abstractmethod
    def paired(self, alternate: BufferDamage) -> TerminalDamage:
        """This scrollback damage with the alternate buffer's damage of the same write."""

    @abstractmethod
    def after_whole_scrollback(self, scrollback: WholeBuffer) -> TerminalDamage:
        """This alternate damage after a write that changed the whole scrollback."""


class WholeBuffer(BufferDamage):
    """The whole buffer changed (cleared, resized, or a mode switched); line updates add nothing."""

    def record(self, line_numbers: Iterable[int]) -> None:
        """Already whole."""

    def changes_anything(self) -> bool:
        return True

    def repaint(self, band: BufferRepaint) -> None:
        band.whole()

    def paired(self, alternate: BufferDamage) -> TerminalDamage:
        return alternate.after_whole_scrollback(self)

    def after_whole_scrollback(self, scrollback: WholeBuffer) -> TerminalDamage:
        return WholeTerminal()


@dataclass
class ChangedLines(BufferDamage):
    """These folded lines changed; collected in place during one write."""

    lines: set[int] = field(default_factory=set)

    def record(self, line_numbers: Iterable[int]) -> None:
        self.lines.update(line_numbers)

    def changes_anything(self) -> bool:
        return bool(self.lines)

    def repaint(self, band: BufferRepaint) -> None:
        band.lines(self.lines)

    def paired(self, alternate: BufferDamage) -> TerminalDamage:
        return BufferDamages(self, alternate)

    def after_whole_scrollback(self, scrollback: WholeBuffer) -> TerminalDamage:
        return BufferDamages(scrollback, self)


class TerminalDamage(ABC):
    """What a write changed across a terminal's two buffers."""

    @abstractmethod
    def changes_anything(self) -> bool: ...

    @abstractmethod
    def repaint(self, view: TerminalRepaint) -> None: ...


class WholeTerminal(TerminalDamage):
    """Both buffers changed whole, or a view (newly attached, finalized) shows the state afresh."""

    def changes_anything(self) -> bool:
        return True

    def repaint(self, view: TerminalRepaint) -> None:
        view.repaint_all()


@dataclass(frozen=True)
class BufferDamages(TerminalDamage):
    """Each buffer's own damage, at least one of them a set of lines."""

    scrollback: BufferDamage
    alternate: BufferDamage

    def changes_anything(self) -> bool:
        return self.scrollback.changes_anything() or self.alternate.changes_anything()

    def repaint(self, view: TerminalRepaint) -> None:
        scrollback, alternate = view.buffer_repaints()
        self.scrollback.repaint(scrollback)
        self.alternate.repaint(alternate)


@dataclass
class Buffer:
    """A terminal buffer (scrollback or alternate)"""

    name: str = "buffer"
    """Name of the buffer (debugging aid)."""
    lines: list[LineRecord] = field(default_factory=list)
    """unfolded lines."""
    line_to_fold: list[int] = field(default_factory=list)
    """An index from folded lines on to unfolded lines."""
    folded_lines: list[LineFold] = field(default_factory=list)
    """Folded lines."""
    scroll_margin: ScrollMargin = ScrollMargin(None, None)
    """Scroll margins"""
    cursor_line: int = 0
    """Folded line index."""
    cursor_offset: int = 0
    """Folded line offset."""
    max_line_width: int = 0
    """The longest line in the buffer."""
    updates: int = 0
    """Updates count (used in caching)."""
    _damage: BufferDamage = field(default_factory=WholeBuffer)

    @property
    def line_count(self) -> int:
        """Total number of lines."""
        return len(self.lines)

    @property
    def height(self) -> int:
        """Height of the buffer (number of folded lines)."""
        height = len(self.folded_lines)
        if (
            height == 1
            and not self.lines[-1].content.plain
            and self.name == "scrollback"
        ):
            height -= 1
        return height

    @property
    def last_line_no(self) -> int:
        """Index of last lines."""
        return len(self.lines) - 1

    @property
    def cursor(self) -> tuple[int, int]:
        """The cursor offset within the un-folded lines."""

        if self.cursor_line >= len(self.folded_lines):
            return (len(self.folded_lines), 0)
        cursor_folded_line = self.folded_lines[self.cursor_line]
        cursor_line_offset = cursor_folded_line.line_offset
        line_no = cursor_folded_line.line_no
        line = self.lines[line_no]
        position = 0
        for folded_line_offset, folded_line in enumerate(line.folds):
            if folded_line_offset == cursor_line_offset:
                position += self.cursor_offset
                break
            position += len(folded_line.content)

        return (line_no, position)

    @property
    def is_blank(self) -> bool:
        """Is this buffer blank (spaces in all lines)?"""
        return not any(
            (line.content.plain.strip() or line.content.spans) for line in self.lines
        )

    def update_cursor(self, line_no: int, cursor_line_offset: int) -> None:
        """Move the cursor to the given unfolded line and offset.

        Sets `cursor_line` and `cursor_offset`.

        Args:
            line_no: Unfolded line number.
            cursor_line_offset: Offset within the line.
        """
        line = self.lines[line_no]
        fold_line_start = self.line_to_fold[line_no]
        position = 0
        fold_offset = 0
        for fold_offset, fold in enumerate(line.folds):
            line_length = len(fold.content)
            if (
                cursor_line_offset >= position
                and cursor_line_offset < position + line_length
            ):
                self.cursor_line = fold_line_start + fold_offset
                self.cursor_offset = cursor_line_offset - position
                break
            position += line_length
        else:
            self.cursor_line = fold_line_start + len(line.folds) - 1
            self.cursor_offset = len(line.folds[-1].content)

    def update_line(self, line_no: int) -> None:
        """Record an updated folded line.

        Args:
            line_no: Folded line number to update.
        """
        self.update_lines((line_no,))

    def update_lines(self, line_numbers: Iterable[int]) -> None:
        """Accumulate folded damage; whole damage absorbs later line updates."""
        self._damage.record(line_numbers)

    def update_all(self) -> None:
        """Invalidate the complete buffer."""
        self._damage = WholeBuffer()

    def begin_updates(self) -> None:
        """Acquire this buffer's damage collection for one parser write."""
        self._damage = ChangedLines()

    def consume_updates(self) -> BufferDamage:
        """Transfer the collected damage; subsequent writes own a fresh collection."""
        damage, self._damage = self._damage, ChangedLines()
        return damage

    def clear(self, updates: int) -> None:
        """Clear the buffer to its initial state.

        Args:
            updates: the initial updates index.

        """
        del self.lines[:]
        del self.line_to_fold[:]
        del self.folded_lines[:]
        self.cursor_line = 0
        self.cursor_offset = 0
        self.max_line_width = 0
        self.updates = updates
        self.update_all()

    def remove_last_line(self) -> None:
        if not self.lines:
            return
        last_line_index = len(self.lines) - 1
        del self.lines[-1]
        del self.folded_lines[self.line_to_fold[last_line_index] :]
        del self.line_to_fold[last_line_index]
        self.updates += 1
        self.update_all()
