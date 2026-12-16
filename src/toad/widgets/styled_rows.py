"""A live block's drawn rows: worker-styled lines are their only height."""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from functools import partial

from rich.segment import Segment
from rich.style import Style

from textual._measurement import INDEPENDENT_HEIGHT, height_dependency
from textual._paint_state import PaintState
from textual.geometry import Size
from textual.strip import Strip
from textual.widget import Widget
from textual.worker import Worker

from toad.app_node import ToadNode
from toad.block_content import SelectsSource
from toad.block_navigation import AtomicBlock
from toad.client.line_blocks import LineBlock
from toad.markdown_links import LinkContext
from toad.no_worker import NoWorker
from toad.widgets.linked_rows import AutoReferenceRendering, LinkedRows, RestylesOnTheme
from toad.widgets.rich_line_renderer import (
    Lines,
    PreparedLines,
)
from toad.widgets.transcript_lines import (
    BlockLines,
    LinePreparation,
    NoStyledLines,
    TranscriptLinesRenderTask,
)


class StyledRows(RestylesOnTheme, LinkedRows, ToadNode, Widget):
    """Rows the render worker styled from `styled_blocks()`, wrapped locally to the width.

    Styled lines are the block's only height, as they are a transcript fragment's. The worker's
    styled source is independent of width; every reader wraps it at the width it is asked about
    (layout) or the widget's own content width (paint), so layout and paint never disagree when
    Textual reuses a cached measurement. Before its first render a block draws no rows;
    afterwards it keeps its last styled source until the next render replaces it, so a restyle
    (theme, link context) recolours without moving a row, and new content changes the height
    once, when its rows arrive.

    Link hover is owned here, not by Textual's id-based path: Rich mints a fresh
    ``_link_id`` on every Style copy, so ``render_widget``'s ``style_links`` never
    matches the hovered frame's id. Each link run's ``meta["drawn"]`` tuple is stable
    across renders, and ``render_line`` applies the hover style to matching segments.
    """

    auto_links = False
    _hovered_drawn: tuple | None = None

    RESTYLE_INTERVAL = 0.25
    _styled: BlockLines = NoStyledLines()
    _render_worker: Worker[None] | NoWorker = NoWorker()
    _styled_content: object = None

    @abstractmethod
    def styled_blocks(self) -> tuple[LineBlock, ...]:
        """The semantic rows the next render styles."""

    def update(self, content: object) -> None:
        """Replace the content; its rows arrive with the next render, without blocking."""
        if content != self._styled_content:
            self._styled_content = content
            self.restyle()

    def layout_extent(self, lines: Lines) -> tuple[int, ...]:
        """Dimensions these rows own in their parent's layout."""
        return (lines.height,)

    @property
    def rows_ready(self) -> bool:
        """Whether the drawn rows are the render worker's for the current blocks.

        The rows come from the render processes, which no message queue owes, so a caller that
        needs them (a click aimed at text, a copy of what is drawn) waits on this receipt."""
        return self._render_worker.is_finished and not self._styled.unstyled(self)

    def invalidate_lines(self) -> None:
        """Restyle for a new theme or link context; the drawn rows stand until then."""
        self._request_render()

    def restyle(self) -> None:
        """The blocks changed; their rows arrive with the next render."""
        self._request_render()

    def _lines(self, width: int) -> Lines:
        """The styled rows at this width: the styled source wrapped locally."""
        if not width:
            return PreparedLines(width, ())
        self._styled = styled = self._styled.rewrap(width)
        return styled

    @property
    def line_sets(self) -> tuple[Lines, ...]:
        width = self.content_size.width
        return (self._lines(width),) if width else ()

    def _request_render(self) -> None:
        if self.is_attached and self._render_worker.is_finished:
            # A widget worker: unmount cancels it and a failure is an app error.
            self._render_worker = self.run_worker(self._render_latest(), group="styled-rows")

    async def _render_latest(self) -> None:
        """Style the current blocks; while they keep changing, again at a bounded rate."""
        renderer = self.app.render_processes
        while self.is_attached:
            blocks, theme = self.styled_blocks(), self.app.colours.line_theme
            context = await LinkContext.acquire(self)
            prepared = await renderer.submit(TranscriptLinesRenderTask(LinePreparation(blocks, theme), context))
            if not self.is_attached:
                return
            if not context.current_for(self) or theme is not self.app.colours.line_theme:
                continue
            width = self.content_size.width
            before = self._lines(width)
            self._styled = prepared.wrap(width, self.app.colours.line_renderer)
            after = self._lines(width)
            # Width 0 is a body never measured yet (no height, so never placed): only layout
            # can give it the width its rows need, so an unmeasured body always asks for one.
            self.refresh(layout=not width or self.layout_extent(before) != self.layout_extent(after))
            if blocks == self.styled_blocks():
                return
            await asyncio.sleep(self.RESTYLE_INTERVAL)

    @height_dependency(INDEPENDENT_HEIGHT)
    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        # The styled rows at this width; the container's height is never read.
        self._styled.schedule_styling(self)
        return self._lines(width).height

    def painted_row(self, strip: Strip, y: int) -> Strip:
        return strip

    def watch_hover_style(self, previous: Style, current: Style) -> None:
        drawn = current.meta.get("drawn") if current.meta else None
        if drawn != self._hovered_drawn:
            self._hovered_drawn = drawn
            self.refresh()

    def _apply_link_hover(self, strip: Strip) -> Strip:
        drawn = self._hovered_drawn
        if drawn is None:
            return strip
        hover_style = self.link_style_hover
        if not hover_style:
            return strip
        return Strip([
            Segment(seg.text, seg.style + hover_style, seg.control)
            if seg.style and seg.style.meta.get("drawn") == drawn
            else seg
            for seg in strip
        ])

    def render_line(self, y: int, paint: PaintState) -> Strip:
        width = self.content_size.width
        strips = self._lines(width).strips_at(self.link_place) if width else ()
        if y >= len(strips):
            return self.blank_row(width, paint)
        strip = self.on_background(strips[y], paint, y)
        strip = self._apply_link_hover(strip)
        return self.painted_row(strip, y)


class StyledAtomicRows(SelectsSource, AtomicBlock, AutoReferenceRendering, StyledRows):
    """Atomic source-selectable styled line-block widget with auto height."""
