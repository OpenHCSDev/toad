"""The shared line renderer: workers style source; native views wrap it at their width.

`toad.client.line_blocks` owns content. Prepared source survives resizing, while each
viewport owns its measured rows. Unprepared source retains its initial preview.
"""

from __future__ import annotations

import io
from abc import ABC, abstractmethod
from collections.abc import Callable, Hashable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from functools import cached_property
from itertools import accumulate, chain, count

from metaclass_registry.mro_dispatch import handles
from rich.syntax import Syntax
from rich.text import Text
from textual.strip import Strip
from toad.client.rich_text_body import RichTextBody
from toad.client.row_preparation import MeasuresFragments
from toad.widgets.rich_line_renderer import (
    LINK_STYLE,
    BlockSpan,
    BlockStrips,
    JoinedStrips,
    Lines,
    LineTheme,
    PreparedBlock,
    PreparedLines,
    RichLineRenderer,
    Row,
    SpanColumnLayout,
    StyledBody,
)
from toad.work_preparation import RetainedBytesStorage

from toad.core.projection import MroProjection
from toad.client.line_blocks import (
    BlockPreparation,
    Body,
    LineBlock,
    LineRole,
    NoBar,
    SpanColumns,
    Spans,
    TextRole,
)
from toad.markdown_links import LinkContext
from toad.markdown_preparation import MarkdownStyleConsole
from toad.message_rows import WireBody
from toad.patch import Patch, PatchCell, StyledPatchCell
from toad.render_backend import ReusableRenderTask


_row_owners = count()


def link_place() -> int:
    """A number for one thing that draws rows (a history fragment, a message being written)."""
    return next(_row_owners)


@dataclass(frozen=True)
class JoinedLines(Lines):
    """A styled prefix and plain continuation keep their own rows and strips."""

    head: Lines
    tail: Lines

    @property
    def width(self) -> int:
        return self.head.width

    @property
    def height(self) -> int:
        return self.head.height + self.tail.height

    def __iter__(self) -> Iterator[Row]:
        return chain(self.head, self.tail)

    def strips_at(self, place: Hashable) -> tuple[Strip, ...] | JoinedStrips:
        # A tail link is distinct from an equal link in the retained prefix.
        return JoinedStrips(self.head.strips_at(place), self.tail.strips_at((place, 1)))


@dataclass(slots=True)
class StyledPatch(Patch, PreparedBlock):
    before_text: dict[int, Text] = field()
    after_text: dict[int, Text] = field()

    def before_cell(self, index: int, role: type[LineRole] = TextRole) -> PatchCell:
        return StyledPatchCell(index + 1, self.before[index], role, styled=self.before_text[index])

    def after_cell(self, index: int, role: type[LineRole] = TextRole) -> PatchCell:
        return StyledPatchCell(index + 1, self.after[index], role, styled=self.after_text[index])


@dataclass(frozen=True)
class LinePreparation(BlockPreparation):
    """Source styling and palette, independent of every viewport's width."""

    theme: LineTheme

    def wrap(self, width: int, renderer: RichLineRenderer) -> BlockLines:
        return BlockLines(width, self, renderer)


class BlockLines(Lines):
    """A viewport retains immutable references to block-owned row snapshots."""

    def schedule_styling(self, owner) -> None:
        """Styled rows need no render."""

    def styled_or(self, unstyled: Callable[[], BlockLines]) -> BlockLines:
        """These rows, while styled; what stands in for them while their render is to come."""
        return self

    def unstyled[T](self, value: T) -> tuple[T, ...]:
        """`value` when these rows still await their render; nothing when they are styled."""
        return ()

    def __init__(self, width: int, preparation: LinePreparation, renderer: RichLineRenderer) -> None:
        self.width, self.preparation, self.renderer = width, preparation, renderer

    def rewrap(self, width: int) -> BlockLines:
        return self if self.width == width else self.preparation.wrap(width, self.renderer)

    @cached_property
    def block_offsets(self) -> tuple[int, ...]:
        return tuple(accumulate((0, *(block.height for block in self.prepared_blocks))))

    def build_strips(self, place: Hashable) -> BlockStrips:
        return BlockStrips(self.prepared_blocks, place, self.block_offsets)

    def update_surface_block(self, binding, block: int) -> bool:
        """Rows without this live binding need a new measured projection."""
        return False

    def block_span(self, accepts: Callable[[BlockSpan], bool]) -> BlockSpan | None:
        """Find a requested child in one walk of the block-owned measurements."""
        first = 0
        for index, block in enumerate(self.prepared_blocks):
            span = BlockSpan(index=index, first=first, height=block.height, drawn=bool(block.height))
            if accepts(span):
                return span
            first += span.height
        return None

    @cached_property
    def prepared_blocks(self) -> Sequence[PreparedLines]:
        draw = self.renderer.at_width(self.width)
        return tuple(block.prepared_rows(self.width, draw) for block in self.preparation.blocks)

    @cached_property
    def height(self) -> int:
        return sum(block.height for block in self.prepared_blocks)

    def __iter__(self) -> Iterator[Row]:
        return chain.from_iterable(self.prepared_blocks)


class NoStyledLines(BlockLines):
    """Rows not styled yet: none at any width until the render worker's rows arrive."""

    prepared_blocks: tuple[PreparedLines, ...] = ()

    def __init__(self, width: int = 0) -> None:
        self.width = width

    def rewrap(self, width: int) -> NoStyledLines:
        return self if self.width == width else NoStyledLines(width)

    def schedule_styling(self, owner) -> None:
        owner.call_later(owner._request_render)

    def styled_or(self, unstyled: Callable[[], BlockLines]) -> BlockLines:
        return unstyled()

    def unstyled[T](self, value: T) -> tuple[T, ...]:
        return (value,)


class PlainLines(BlockLines):
    """Unstyled source measurement before its first worker result arrives."""

    def __init__(self, width: int, renderer: RichLineRenderer, blocks: tuple[LineBlock, ...]) -> None:
        super().__init__(width, LinePreparation(blocks, renderer.theme), renderer)


class RowAcquisition(ABC):
    """The source witness and rows acquired by one fragment."""

    @property
    @abstractmethod
    def preparation(self) -> LinePreparation | NoRows: ...

    def current_for(self, theme: LineTheme) -> RowAcquisition:
        """These rows, if they can be drawn in this palette; otherwise no rows."""
        return self

    def for_view(self, width: int, theme: LineTheme) -> BlockLines:
        return self.current_for(theme).viewed(width)

    def retains(self, lines: BlockLines, theme: LineTheme) -> bool:
        return self.current_for(theme).holds(lines)

    def plain(self, width: int, renderer: RichLineRenderer, blocks: tuple[LineBlock, ...]) -> MeasuredRows:
        return self.current_for(renderer.theme).rewrapped_plain(width, renderer, blocks)

    def replacing(self, row, width: int, theme: LineTheme):
        """What these rows ask of the page row they replace."""
        return self.current_for(theme).replaced_at(row, width)

    @abstractmethod
    def viewed(self, width: int) -> BlockLines: ...

    @abstractmethod
    def holds(self, lines: BlockLines) -> bool: ...

    @abstractmethod
    def replaced_at(self, row, width: int): ...

    @abstractmethod
    def standing_in_for(self, previous: RowAcquisition) -> RowAcquisition:
        """What draws in this fragment's place until its next rows arrive."""

    def rewrapped_plain(self, width: int, renderer: RichLineRenderer,
                        blocks: tuple[LineBlock, ...]) -> MeasuredRows:
        lines = PlainLines(width, renderer, blocks)
        return PlainRows(lines.preparation, lines)

    def retained_blocks(self, source: LinePreparation, context: LinkContext) -> dict[int, LineBlock]:
        """Already styled children of this source revision, indexed in the new source."""
        return {}


class NoRows(RowAcquisition):
    retained_bytes = 0

    @property
    def preparation(self) -> NoRows:
        return self

    def viewed(self, width: int) -> NoStyledLines:
        return NoStyledLines(width)

    def holds(self, lines: BlockLines) -> bool:
        return False

    def replaced_at(self, row, width: int):
        """Nothing drawable yet: the page measures again once rows exist."""
        return row.measured_again()

    def standing_in_for(self, previous: RowAcquisition) -> RowAcquisition:
        return previous


@dataclass
class MeasuredRows(RowAcquisition):
    source: LinePreparation
    lines: BlockLines

    @property
    def preparation(self) -> LinePreparation:
        return self.lines.preparation

    def current_for(self, theme: LineTheme) -> RowAcquisition:
        return self if self.source.theme is theme else NoRows()

    def viewed(self, width: int) -> BlockLines:
        self.lines = self.lines.rewrap(width)
        return self.lines

    def holds(self, lines: BlockLines) -> bool:
        return self.lines.preparation is lines.preparation

    def rewrapped_plain(self, width: int, renderer: RichLineRenderer,
                        blocks: tuple[LineBlock, ...]) -> MeasuredRows:
        self.lines = self.lines.rewrap(width)
        return self

    def replaced_at(self, row, width: int):
        return row.replaced_by(self.viewed(width))

    def standing_in_for(self, previous: RowAcquisition) -> RowAcquisition:
        return self

    def plain(self, width: int, renderer: RichLineRenderer, blocks: tuple[LineBlock, ...]) -> MeasuredRows:
        # Synchronous rows depend on style values, including a divider's fade.
        # Async publication/retention still requires the captured theme identity.
        if self.source.theme == renderer.theme:
            return self.rewrapped_plain(width, renderer, blocks)
        return super().plain(width, renderer, blocks)


@dataclass
class AcquiredRows(MeasuredRows):
    context: LinkContext

    def retained_blocks(self, source: LinePreparation, context: LinkContext) -> dict[int, LineBlock]:
        if self.source.theme is not source.theme or self.context != context:
            return {}
        previous = tuple(zip(self.source.blocks, self.lines.preparation.blocks, strict=True))
        retained = {}
        for index, ((original, prepared), block) in enumerate(zip(previous, source.blocks)):
            if block != original:
                break
            retained[index] = prepared
        remaining = min(len(previous), len(source.blocks)) - len(retained)
        for distance in range(1, remaining + 1):
            original, prepared = previous[-distance]
            if source.blocks[-distance] != original:
                break
            retained[len(source.blocks) - distance] = prepared
        return retained


class PlainRows(MeasuredRows):
    def holds(self, lines: BlockLines) -> bool:
        return self.lines.preparation.blocks is lines.preparation.blocks


@dataclass(frozen=True)
class TranscriptLinesRenderTask(
    RetainedBytesStorage,
    MroProjection[LineBlock],
    ReusableRenderTask[LinePreparation],
):
    pass

    """Style one source once; width never enters the worker contract."""

    preparation: LinePreparation
    context: LinkContext

    @property
    def blocks(self) -> tuple[LineBlock, ...]:
        """The original source witness, never the normalized drawing blocks."""
        return self.preparation.blocks

    def current_for(self, view) -> bool:
        return self.context.current_for(view) and self.preparation.theme is view.app.colours.line_theme

    def hold(self, view, fragment, lines: LinePreparation) -> bool:
        return self.current_for(view) and fragment.hold_lines(
            self, lines.wrap(view.line_width, view.app.colours.line_renderer)
        )


    def execute(self) -> LinePreparation:
        return LinePreparation(
            tuple(self.project_value(block) for block in self.blocks), self.preparation.theme
        )

    @handles(LineBlock)
    def unchanged(self, block: LineBlock) -> LineBlock:
        return block

    @handles(Body)
    def body(self, block: Body) -> LineBlock:
        return block.prepare(self.markdown)

    def markdown(self, block: Body) -> StyledBody:
        console = MarkdownStyleConsole(self.preparation.theme, force_terminal=True, file=io.StringIO())
        return StyledBody(block, console.prepare(block.text, self.context))

    @handles(WireBody)
    def wire_body(self, block: WireBody) -> LineBlock:
        return self.project_value(block.prepared_in(self.context))

    @handles(RichTextBody)
    def rich_text(self, block: RichTextBody) -> StyledBody:
        return StyledBody(block, (block.content,))

    @handles(SpanColumns)
    def columns(self, block: SpanColumns) -> SpanColumnLayout:
        return SpanColumnLayout(block, self.preparation.theme)

    @handles(Spans)
    def spans(self, block: Spans) -> StyledBody:
        text = Text.assemble(
            *((span.text, self.preparation.theme.style(span.role) + LINK_STYLE.project_value(span.link)) for span in block.spans),
            tab_size=4,
        )
        return self.rich_text(RichTextBody(text, role=TextRole, bar=NoBar))

    @handles(Patch)
    def patch(self, block: Patch) -> StyledPatch:
        def highlight(lines: dict[int, str], path: str):
            code = "\n".join(lines.values()).expandtabs(4)
            syntax = Syntax(
                code,
                Syntax.guess_lexer(path, code),
                theme=self.preparation.theme.syntax.pygments_theme,
                background_color="default",
            )
            return dict(zip(lines, syntax.highlight(code).split("\n", allow_blank=True)))

        return StyledPatch(
            block.before_path,
            block.after_path,
            block.before,
            block.after,
            block.groups,
            highlight(block.before, block.before_path),
            highlight(block.after, block.after_path),
        )


@dataclass(frozen=True)
class TranscriptLinesBatchRenderTask(ReusableRenderTask[tuple[LinePreparation, ...]]):
    def result_size(self, result: tuple[LinePreparation, ...]) -> int:
        return 64 + sum(preparation.retained_bytes for preparation in result)

    """Style several newly acquired sources in one worker round trip."""

    items: tuple[TranscriptLinesRenderTask, ...]

    @classmethod
    async def render_for(cls, view, preparations, *, previous=()):
        """One captured reference source for a batch; requests own result publication."""
        preparations = tuple(preparations)
        if not preparations:
            return ()
        previous = tuple(previous) or (NoRows(),) * len(preparations)
        context = await LinkContext.acquire(view)
        retained = tuple(acquired.retained_blocks(source, context)
                         for acquired, source in zip(previous, preparations, strict=True))
        items = tuple(TranscriptLinesRenderTask(preparation, context) for preparation in preparations)
        pending = tuple(replace(item, preparation=replace(item.preparation, blocks=tuple(
            block for index, block in enumerate(item.blocks) if index not in held
        ))) for item, held in zip(items, retained, strict=True))
        work = tuple(item for item in pending if item.blocks)
        rendered = iter(await view.app.render_processes.submit(cls(work)) if work else ())
        result = []
        for item, pending_item, held in zip(items, pending, retained, strict=True):
            changed = iter(next(rendered).blocks if pending_item.blocks else ())
            lines = replace(item.preparation, blocks=tuple(
                held[index] if index in held else next(changed)
                for index in range(len(item.blocks))
            ))
            result.append((item, lines))
        return tuple(result)

    def execute(self) -> tuple[LinePreparation, ...]:
        return tuple(item.execute() for item in self.items)


class LineTarget(MeasuresFragments):
    """A Textual destination fragments are measured for: their styled rows at its line width."""

    def fragment_height(self, fragment) -> int:
        return fragment.lines_for(self.line_width, self.app.colours.line_theme).height

    @property
    def measurable(self) -> bool:
        return self.line_width > 0

    def unprepared(self, fragment) -> tuple[object, ...]:
        return fragment.lines_for(self.line_width, self.app.colours.line_theme).unstyled(fragment)

    async def render_rows(self, waiting):
        """Each fragment's request and its styled lines, from one worker round trip."""
        theme = self.app.colours.line_theme
        return await TranscriptLinesBatchRenderTask.render_for(
            self, (LinePreparation(fragment.line_blocks, theme) for fragment in waiting))

    def hold_row(self, waiting, row) -> None:
        task, lines = row
        task.hold(self, waiting, lines)
