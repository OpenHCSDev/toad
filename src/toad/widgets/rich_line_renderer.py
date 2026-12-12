from __future__ import annotations

import io
from abc import ABC, abstractmethod
from bisect import bisect_right
from collections.abc import Hashable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import count, zip_longest

from metaclass_registry.mro_dispatch import handles
from rich._wrap import divide_line
from rich.cells import cell_len, set_cell_size
from rich.columns import Columns
from rich.console import Console
from rich.containers import Renderables
from rich.padding import Padding
from rich.segment import Segment
from rich.style import Style, Style as RichStyle
from rich.text import Text
from textual.strip import Strip
from toad.client.line_blocks import (
    Body,
    Divider,
    Gap,
    LineBlock,
    LineLink,
    LineRole,
    MutedRole,
    NoLink,
    SpanColumns,
    Spans,
    Summary,
    SurfaceBlock,
)
from toad.client.line_painting import LineBlockPainter, LinkPresentation
from toad.client.rich_text_body import RichTextBody
from toad.link_click import OpenLineLink
from toad.message_rows import DIVIDER_TIME, CellRoom, WireBody
from toad.patch import DiffSettings, NoPatchCell, Patch, PatchCell, PatchRowPainter
from toad.rich_preparation import SyntaxPalette
from ui_theme.scheme import MutedColour, ThemeColour


class StyleTintPalette(ABC):
    """Contract base for a colour palette that tints Rich styles."""

    __slots__ = ()

    @abstractmethod
    def tint_style(self, style: RichStyle, amount: float) -> RichStyle:
        ...


Row = tuple[Segment, ...]


@dataclass(frozen=True)
class LineTheme:
    """Fully resolved role styles for one theme and terminal colour system."""

    styles: Mapping[type[LineRole], Style]
    color_system: str
    diff: DiffSettings = field(default_factory=DiffSettings)
    syntax: SyntaxPalette = SyntaxPalette(False, True)

    def style(self, role: type[LineRole]) -> Style:
        return self.styles[role]

    def bar_style(self, role: type[LineRole]) -> Style:
        """How a block's edge mark is drawn, which is not how its text is drawn.

        The bar is one column of colour standing next to a whole line of it, so at the
        same weight it reads as fainter than the words beside it. Bold is the one step
        that lifts it in true colour and in ANSI alike; a brighter hue would need a
        second palette entry per role and would drift from the text it belongs to.
        """
        return self.style(role) + Style(bold=True)

    @staticmethod
    def _style(role: type[LineRole], style: Style, palette: StyleTintPalette) -> Style:
        if role.background_tint:
            style = palette.tint_style(style, role.background_tint)
        return style + Style(italic=role.italic or None, bold=role.bold or None, underline=role.underline or None)

    def with_colour(self, colour: type[ThemeColour], style: Style, palette: StyleTintPalette) -> LineTheme:
        """This theme with one colour drawn another way, as a fade draws it part of the way through."""
        return replace(
            self,
            styles={
                role: self._style(role, style, palette) if role.colour is colour else held
                for role, held in self.styles.items()
            },
        )

    @classmethod
    def of(cls, colours) -> LineTheme:
        # Native ANSI text retains its distinct dim attribute rather than a palette guess.
        muted = colours.ink.muted(colours.colour(MutedColour))
        return cls(
            {
                role: cls._style(
                    role,
                    muted if role.colour is MutedColour else Style(color=colours.colour(role.colour).rich_color),
                    colours.schemes[colours.app.theme].palette,
                )
                for role in LineRole.members_with(LineRole)
            },
            colours.depth.name,
            diff=colours.app.settings.diff,
            syntax=SyntaxPalette.of(colours.app),
        )


class LinkStyle(LinkPresentation[Style]):
    """The style that makes text run a link's action when clicked; text that leads nowhere is plain."""

    @handles(LineLink)
    def linked(self, link: LineLink) -> Style:
        return Style(underline=link.rich_underline, meta={"@click": OpenLineLink(link)})

    @handles(NoLink)
    def plain(self, link: NoLink) -> Style:
        return Style.null()


LINK_STYLE = LinkStyle()


def _fit(text: str, width: int) -> str:
    """A header occupies one physical row, clipped in terminal cells."""
    text = " ".join(_plain_lines(text))
    if width <= 0:
        return ""
    return text if cell_len(text) <= width else set_cell_size(text, width - 1) + "…"


def _text_width(block: Body | RichTextBody, width: int) -> int:
    """The cells a body's text wraps at: the width less its bar."""
    return max(1, width - cell_len(block.bar.bar_mark))


def _clickable(rows: list[Row]) -> list[Row]:
    """Give each Markdown link the click action that opens it; Rich marks a link's cells with its address only."""

    def linked(segment: Segment) -> Segment:
        style = segment.style
        if style is None or not style.link:
            return segment
        return Segment(segment.text, style + LINK_STYLE.project_value(style.link.target), segment.control)

    return [tuple(map(linked, row)) for row in rows]


def _each_link_apart(rows: Iterable[Row], place: Hashable) -> tuple[Row, ...]:
    """Rows whose every link is told apart from equal links drawn elsewhere.

    Textual highlights the cells that share the hovered cell's link identity,
    and Rich gives equal styles one identity: two rows naming the same thread
    carried one, so the pointer over one name lit them all. A link here is a
    run of cells with one click action, which wrapping may carry onto the
    next row. Each run is marked with where it is drawn: the number of what
    draws these rows and the run's number within them. The same link drawn
    again by the same owner (restyled text, another width) keeps its mark,
    so it stays highlighted under a pointer that has not moved.
    """
    action, apart, runs = None, Style.null(), count()

    def placed(segment: Segment) -> Segment:
        nonlocal action, apart
        style = segment.style
        click = style.meta.get("@click") if style is not None else None
        if click is None:
            if segment.text.strip():
                action = None
            return segment
        if click != action:
            action, apart = click, Style.from_meta({"drawn": (place, next(runs))})
        return Segment(segment.text, style + apart, segment.control)

    return tuple(tuple(map(placed, row)) for row in rows)


def _plain_lines(text: str) -> list[str]:
    """A body's text as plain mode draws it: one string per source line, tabs expanded."""
    return [line.expandtabs(4) for line in text.splitlines() or [""]]


def _plain_spans(line: str, width: int) -> range:
    """Where plain mode breaks a line into rows: every `width` characters."""
    return range(0, max(1, len(line)), width)


class PatchLayout:
    """Diff geometry used by the native row painter."""

    def __init__(self, patch: Patch, width: int, settings: DiffSettings) -> None:
        self.patch, self.settings = patch, settings
        self.number_width = patch.number_width
        longest = max(
            (cell_len(line.expandtabs(4)) for line in (*patch.before.values(), *patch.after.values())), default=0
        )
        self.rows = settings.view.rows_at(width, 2 * (longest + self.number_width + 4) + 3)
        self.pane_width = self.rows.pane_width(width)
        self.prefix_width = self.rows.number_columns(self.number_width) + settings.marks.width
        self.pane_width = settings.wrap.fitted_width(self.pane_width, longest + self.prefix_width)
        self.code_width = max(1, self.pane_width - self.prefix_width)

    def breaks(self, text: str) -> list[int]:
        return divide_line(text, self.code_width, fold=True) if self.settings.wrap.enabled else []


class PatchPainter(PatchRowPainter[list[Text]]):
    """Paint one diff row: a numbered line with its gutter, or a blank pane where a side has no line."""

    def __init__(self, layout: PatchLayout, theme: LineTheme) -> None:
        self.layout, self.theme, self.patch = layout, theme, layout.patch

    def paired(self, left: list[Text], right: list[Text]) -> list[Text]:
        blank, divider = Text(" " * self.layout.pane_width), Text(" │ ", style=self.theme.style(MutedRole))
        return [a + divider + b for a, b in zip_longest(left, right, fillvalue=blank)]

    @handles(PatchCell)
    def line(self, cell: PatchCell, prefix: str) -> list[Text]:
        layout = self.layout
        tint = Style(bgcolor=self.theme.style(cell.role).bgcolor)
        prefix += layout.settings.marks.prefix(cell.role)
        gutter_style = self.theme.style(cell.role.gutter())
        text = cell.code.copy()
        rows = []
        for index, chunk in enumerate(text.divide(layout.breaks(text.plain))):
            chunk.truncate(layout.code_width, overflow="crop", pad=True)
            chunk.stylize(tint)
            rows.append(Text(prefix if index == 0 else " " * layout.prefix_width, style=gutter_style) + chunk)
        return rows

    @handles(NoPatchCell)
    def absent(self, cell: NoPatchCell, prefix: str) -> list[Text]:
        return [Text(" " * self.layout.pane_width)]


class Lines(ABC):
    """Rows at one width; storage and composition own their height and iteration."""

    width: int

    @abstractmethod
    def __iter__(self) -> Iterator[Row]: ...

    @property
    @abstractmethod
    def height(self) -> int: ...

    @cached_property
    def content_width(self) -> int:
        return max((sum(segment.cell_length for segment in row) for row in self), default=self.width)

    def strips_at(self, place: Hashable) -> tuple[Strip, ...] | JoinedStrips | BlockStrips:
        """Link placement decorates this view's paint, never shared preparation."""
        placed = self.__dict__.setdefault("placed_strips", {})
        if place not in placed:
            placed[place] = self.build_strips(place)
        return placed[place]

    def build_strips(self, place: Hashable) -> tuple[Strip, ...] | BlockStrips:
        return tuple(Strip(row).extend_cell_length(self.width) for row in _each_link_apart(self, place))


@dataclass(frozen=True, slots=True)
class PreparedLines(Lines, LineBlock):
    """Immutable rows can also supply an already laid-out part of a fragment."""

    width: int
    rows: tuple[Row, ...]
    retained_bytes: int = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "retained_bytes",
            64 + sum(64 + 64 * len(row) + 4 * sum(len(segment.text) for segment in row) for row in self.rows),
        )

    def __iter__(self) -> Iterator[Row]:
        return iter(self.rows)

    @property
    def height(self) -> int:
        return len(self.rows)

    def prepared_rows(self, width: int, draw) -> PreparedLines:
        if width != self.width:
            raise ValueError("Prepared rows belong to a different width")
        return self


@dataclass(frozen=True)
class JoinedStrips:
    """Integer row positions across two existing strip collections; no slicing."""

    head: tuple[Strip, ...] | JoinedStrips | BlockStrips
    tail: tuple[Strip, ...] | JoinedStrips | BlockStrips

    def __len__(self) -> int:
        return len(self.head) + len(self.tail)

    def __getitem__(self, index: int) -> Strip:
        index = range(len(self))[index]
        return self.head[index] if index < len(self.head) else self.tail[index - len(self.head)]


@dataclass(frozen=True)
class BlockStrips:
    """Index existing child snapshots without flattening a message on each live update."""

    blocks: Sequence[Lines]
    place: Hashable
    offsets: tuple[int, ...]

    def __len__(self) -> int:
        return self.offsets[-1]

    def __getitem__(self, index: int) -> Strip:
        index = range(len(self))[index]
        block = bisect_right(self.offsets, index) - 1
        return self.blocks[block].strips_at((self.place, block))[index - self.offsets[block]]


class PreparedBlock(LineBlock):
    """A prepared source owns one immutable row snapshot; views borrow it."""

    _rows: PreparedLines = PreparedLines(width=-1, rows=())

    def prepared_rows(self, width: int, draw) -> PreparedLines:
        rows = self._rows
        if rows.width != width:
            self._rows = rows = draw(self)
        return rows


class SpanColumnLayout(Columns, PreparedBlock):
    """Shared span-cell layout for immediate, styled and widget presentations.

    Inherits Rich's complete-cell fitting and narrow wrapping. Original span
    links remain clickable even before styled worker output arrives.
    """

    def __init__(self, block: SpanColumns, theme: LineTheme) -> None:
        self.indent = block.indent
        cells = [
            Text.assemble(
                *(
                    (span.text, theme.style(span.role) + LINK_STYLE.project_value(span.link))
                    for span in cell
                )
            )
            for cell in block.cells
        ]
        super().__init__(cells, padding=(0, 2))

    def rows(self, console: Console) -> tuple[Row, ...]:
        layout = Padding(self, (0, 0, 0, min(self.indent, max(0, console.width - 1))))
        return tuple(tuple(row) for row in console.render_lines(layout, console.options, pad=False))


@dataclass
class StyledBody(PreparedBlock):
    source: Body | RichTextBody
    content: tuple

    @property
    def selection_text(self) -> str:
        return self.source.selection_text


class RichLineRenderer(LineBlockPainter[None]):
    """Paint each primitive through its most-specific declared renderer."""

    def __init__(self, theme: LineTheme, width: int = 1) -> None:
        self.theme, self.width = theme, max(1, width)
        self.output: list[Row] = []

    @cached_property
    def console(self) -> Console:
        return Console(
            width=self.width,
            color_system=self.theme.color_system,
            force_terminal=True,
            file=io.StringIO(),
            legacy_windows=False,
        )

    def at_width(self, width: int) -> RichLineRenderer:
        self.width = self.console.width = max(1, width)
        return self

    def __call__(self, block: LineBlock) -> PreparedLines:
        return PreparedLines(self.width, self.rows((block,)))

    def rows(self, blocks: tuple[LineBlock, ...]) -> tuple[Row, ...]:
        self.output = []
        for block in blocks:
            self.project_value(block)
        return tuple(self.output)

    @handles(SurfaceBlock)
    def live_surface(self, block: SurfaceBlock) -> None:
        """The owning page binds this slot after worker preparation."""

    @handles(Patch)
    def patch(self, patch: Patch) -> None:
        layout = PatchLayout(patch, self.width, self.theme.diff)
        painter = PatchPainter(layout, self.theme)
        console, muted = self.console, self.theme.style(MutedRole)
        self.output.append((Segment(_fit(patch.title, self.width), muted),))
        for group_index, group in enumerate(patch.row_groups(layout.rows)):
            if group_index:
                self.output.append((Segment("…", muted),))
            for old, new in group:
                self.output.extend(tuple(row.render(console)) for row in painter.row(layout.rows, old, new))

    @handles(RichTextBody)
    def rich_text(self, block: RichTextBody) -> None:
        inner = _text_width(block, self.width)
        console = self.console
        rows = [
            tuple(row)
            for row in console.render_lines(
                block.content, console.options.update(width=inner), style=self.theme.style(block.role), pad=False
            )
        ]
        self._body_rows(block, rows)

    @handles(Divider)
    def divider(self, block: Divider) -> None:
        groups = DIVIDER_TIME.project_value(block.timestamp, block.spans, CellRoom(self.width), block.age)
        rule, bold = self.theme.style(block.role), Style(bold=True)
        rule_clickable = rule + LINK_STYLE.project_value(block.rule_link)
        # Fit actual content, not a guessed phone width. Each semantic span and
        # the complete recorded time survive wrapping, including long names.
        inset = min(1, (self.width - 1) // 2)
        for spans in groups:
            content = Text.assemble(*(
                (span.text, self.theme.style(span.link.heading_role(span.role, block.role))
                 + bold + LINK_STYLE.project_value(span.link.otherwise(lambda: block.rule_link)))
                for span in spans
            ))
            for row in self.console.render_lines(
                content, self.console.options.update(width=self.width - 2 * inset), pad=False
            ):
                title = (Segment(" " * inset, rule_clickable), *row, Segment(" " * inset, rule_clickable))
                length = sum(segment.cell_length for segment in title)
                left = max(0, (self.width - length) // 2)
                self.output.append((Segment("─" * left, rule_clickable), *title,
                                    Segment("─" * max(0, self.width - left - length), rule_clickable)))

    @handles(Summary)
    def summary(self, block: Summary) -> None:
        self.output.append(tuple(
            Segment(span.text, self.theme.style(span.role) + LINK_STYLE.project_value(span.link))
            for span in block.fitted(self.width)
        ))

    @handles(Spans)
    def spans(self, block: Spans) -> None:
        content = Text.assemble(*(
            (span.text, self.theme.style(span.role) + LINK_STYLE.project_value(span.link))
            for span in block.spans
        ))
        self.output.extend(
            tuple(row) for row in self.console.render_lines(
                content, self.console.options, pad=False
            )
        )

    @handles(PreparedLines)
    def prepared(self, block: PreparedLines) -> None:
        self.output.extend(block.prepared_rows(self.width, self).rows)

    @handles(Gap)
    def gap(self, block: Gap) -> None:
        self.output.append(())

    @handles(WireBody)
    def wire_body(self, block: WireBody) -> None:
        self.body(Body(block.text, bar=block.bar))

    @handles(SpanColumns)
    def span_columns(self, block: SpanColumns) -> None:
        self.prepared_columns(SpanColumnLayout(block, self.theme))

    @handles(SpanColumnLayout)
    def prepared_columns(self, block: SpanColumnLayout) -> None:
        self.output.extend(block.rows(self.console))

    @handles(StyledBody)
    def styled_body(self, block: StyledBody) -> None:
        source = block.source
        rows = _clickable(
            [
                tuple(line)
                for line in self.console.render_lines(
                    Renderables(block.content),
                    self.console.options.update(width=_text_width(source, self.width)),
                    style=self.theme.style(source.role),
                    pad=False,
                )
            ]
        )
        self._body_rows(source, rows)

    @handles(Body)
    def body(self, block: Body) -> None:
        inner = _text_width(block, self.width)
        style = self.theme.style(block.role)
        self._body_rows(
            block,
            [
                (Segment(line[start : start + inner], style),)
                for line in _plain_lines(block.text)
                for start in _plain_spans(line, inner)
            ],
        )

    def _body_rows(self, block: Body | RichTextBody, rows: list[Row]) -> None:
        prefix = Segment(block.bar.bar_mark, self.theme.bar_style(block.bar))
        rows = [(prefix, *row) for row in rows]
        self.output.extend(rows)


@dataclass(frozen=True)
class BlockSpan:
    """One source child's measured rows in its containing lines."""

    index: int
    first: int
    height: int
    drawn: bool

    def contains(self, row: int) -> bool:
        return self.first <= row < self.first + self.height
