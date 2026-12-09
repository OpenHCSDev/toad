"""Live and committed bodies draw worker-styled rows of their text, wrapped locally.

Text appends coalesce while styling; resizing never requests source styling.
"""

from __future__ import annotations

from typing import TypedDict

from toad.block_content import SelectsSource
from toad.block_navigation import AtomicBlock
from toad.client.line_blocks import (
    Body,
    LineBlock,
    LineRole,
    MarkdownBody,
    NoBar,
    TextRole,
)
from toad.native_style import AutoHeight
from toad.widgets.linked_rows import ReferenceRendering
from toad.widgets.styled_rows import StyledRows


class BodyStyle(TypedDict, total=False):
    """How a `LineMarkdown` draws its text: the keywords its constructor takes after the text."""

    role: type[LineRole]
    bar: type[LineRole]
    body: type[Body]


class LineMarkdown(SelectsSource, AtomicBlock, AutoHeight, StyledRows, ReferenceRendering):
    """Draw the declared body; selection copies the original source text."""

    def __init__(self, text: str = "", *, role: type[LineRole] = TextRole,
                 bar: type[LineRole] = NoBar, body: type[Body] = MarkdownBody) -> None:
        super().__init__()
        self._styled_content = text
        self.role, self.bar, self.body_type = role, bar, body

    @property
    def text(self) -> str:
        return self._styled_content

    def line_blocks(self, text: str) -> tuple[LineBlock, ...]:
        """Semantic rows for this text; subclasses may add a final row."""
        return self.body_type(text, role=self.role, bar=self.bar).presentation()

    def styled_blocks(self) -> tuple[LineBlock, ...]:
        return self.line_blocks(self.text)

    @property
    def block(self) -> LineBlock:
        return self.line_blocks(self.text)[0]

    def get_clipboard_text(self) -> str:
        return self.text

    def append(self, text: str) -> None:
        self.update(self.text + text)
