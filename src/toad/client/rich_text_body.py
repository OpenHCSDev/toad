from __future__ import annotations

from dataclasses import dataclass
from io import StringIO

from rich.console import Console
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from toad.client.line_blocks import LineBlock, LineRole, MutedRole, ToolOutputRole


@dataclass(frozen=True)
class RichTextBody(LineBlock):
    """Decoded terminal text retains its spans in the shared line renderer."""

    content: Text
    role: type[LineRole] = ToolOutputRole
    bar: type[LineRole] = MutedRole

    @property
    def selection_text(self) -> str:
        return self.content.plain

    @property
    def segments(self) -> tuple[Segment, ...]:
        """The decoded output as styled runs, its own line breaks kept, for a frontend that
        lays text out itself rather than through a Rich console."""
        return tuple(self.content.render(Console(file=StringIO(), force_terminal=True, width=10_000), end=""))


def palette_colour(style: Style, ansi) -> str | None:
    """A Rich style's foreground as the theme's terminal palette draws it: an ANSI number in
    `ansi`, a true colour as written; None when the style keeps the default colour."""
    colour = style.color
    if colour is not None and colour.number is not None and colour.number < len(ansi):
        return ansi[colour.number].hex
    if colour is not None and colour.triplet is not None:
        return colour.triplet.hex
    return None
