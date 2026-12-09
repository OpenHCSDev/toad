"""Line-block rows: a live message headed as history heads it, the pinned header, and the activity-group row."""

from __future__ import annotations

from dataclasses import replace

from agent_comms.ui_model.message_category import MessageCategory
from metaclass_registry.mro_dispatch import handles
from rich.style import Style
from textual import on
from textual._measurement import INDEPENDENT_HEIGHT, height_dependency
from textual._paint_state import PaintState
from textual.events import Mount
from textual.geometry import Size
from textual.selection import Selection
from textual.strip import Strip
from textual.widget import Widget
from ui_theme.effects import NEW_MESSAGE, Mix

from toad.block_content import BlockContent
from toad.block_navigation import CategorizedBlock, ConversationBlock
from toad.client.agent_activity import AgentActivityPresentation
from toad.client.block_claim import block_claim
from toad.client.fragment_parts import FragmentToggle
from toad.client.history_changes import HeaderPin, PinsMessageHeader
from toad.client.line_blocks import Divider, Gap, LineBlock
from toad.commit_claims import CommitParticipant
from toad.frame_presentation import Animated, EffectInContent
from toad.message_rows import LiveMessageClock, MessageClock, MessageRow
from toad.native_style import (
    AutoHeight,
    FillWidth,
    ScreenOverlay,
    SpacedAbove,
    StartsHidden,
)
from toad.widgets.line_markdown import LineMarkdown
from toad.widgets.linked_rows import LinkedRows, MessageRowBlock
from toad.widgets.rich_line_renderer import (
    LineTheme,
    RichLineRenderer,
)
from toad.widgets.transcript_lines import (
    BlockLines,
    NoRows,
    RowAcquisition,
)


class LineBlockRow(FillWidth, AutoHeight, LinkedRows, Widget):
    """One semantic line block, drawn exactly as transcript history draws it."""


    def __init__(self, block: LineBlock) -> None:
        super().__init__()
        self.block = block
        self._lines: RowAcquisition = NoRows()

    @property
    def line_theme(self) -> LineTheme:
        return self.app.colours.line_theme

    def update_block(self, block: LineBlock) -> None:
        if block != self.block:
            self.block, self._lines = block, NoRows()
            self.refresh(layout=True)

    @property
    def line_sets(self) -> tuple[BlockLines, ...]:
        return (self.prepared_lines(self.size.width),)

    @property
    def drawn_blocks(self) -> tuple[LineBlock, ...]:
        """The blocks this row draws, top to bottom: its one block."""
        return (self.block,)

    def prepared_lines(self, width: int) -> BlockLines:
        measured = self._lines.plain(
            width, RichLineRenderer(self.line_theme, width), self.drawn_blocks
        )
        self._lines = measured
        return measured.lines

    def render_line(self, y: int, paint: PaintState) -> Strip:
        width = self.size.width
        if not width:
            return self.blank_row(width, paint)
        lines = self.prepared_lines(width)
        if y >= lines.height:
            return self.blank_row(width, paint)
        return self.on_background(lines.strips_at(self.link_place)[y], paint, y)

    @height_dependency(INDEPENDENT_HEIGHT)
    def get_content_height(self, container: Size, viewport: Size, width: int) -> int:
        return self.prepared_lines(width).height


class ConversationLineBlock(BlockContent, LineBlockRow):
    """A line block in the conversation: navigable and selectable like any block."""

    def get_selection(self, selection: Selection) -> tuple[str, str]:
        return selection.extract(self.block.selection_text), "\n"


class StickyHeader(HeaderPin, StartsHidden, ScreenOverlay, LineBlockRow):
    """`HeaderPin` as line blocks docked over the window's top row, drawn as the flow draws the
    message's own header block."""

    ALLOW_SELECT = False

    def __init__(self, window: PinsMessageHeader) -> None:
        super().__init__(Gap())
        self.window = window
        self.headers: tuple[LineBlock, ...] = ()

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.dock = "top"
        self.styles.layer = "float"

    @property
    def drawn_blocks(self) -> tuple[LineBlock, ...]:
        return self.headers

    def draw_pinned(self, headers: tuple[Divider, ...], x: int, width: int, push_y: int = 0) -> None:
        if headers != self.headers:
            self.headers, self._lines = headers, NoRows()
            self.refresh(layout=True)
        if self.styles.width is None or self.styles.width.value != width:
            self.styles.width = width
        if self.styles.offset.x.value != x or self.styles.offset.y.value != push_y:
            self.styles.offset = (x, push_y)

    @handles(FragmentToggle)
    def toggle_pinned_fragment(self, link: FragmentToggle) -> None:
        """Clicking ▼, the route arrow, or the outside rules on the top row's own pinned header
        toggles its fragment in the owning page view."""
        for page in self.window.page_views:
            if any(fragment.key == link.key for fragment in page.toggleable_fragments()):
                page.toggle_fragment(link)
                return

    def show_pin(self, shown: bool) -> None:
        self.display = shown


class HeadedBody(Animated[Mix], LineMarkdown):
    """A live message drawn as the blocks saved history draws for it: a gap and the header
    for each route, then its text.

    A message that has just arrived fades its header rows in from the accent colour.
    """

    def __init__(self, text: str = "", *, headers: tuple[Divider, ...] = (),
                 clock: MessageClock = LiveMessageClock(), **body) -> None:
        super().__init__(text, **body)
        self.headers = tuple(replace(header, timestamp=clock.event_time) for header in headers)
        self.fresh = clock.fresh
        self.tooltip = clock.display()[1]

    @property
    def leading(self) -> tuple[LineBlock, ...]:
        return tuple(block for header in self.headers for block in (Gap(), header))

    def styled_blocks(self) -> tuple[LineBlock, ...]:
        return (*self.leading, *super().styled_blocks())

    @property
    def leading_height(self) -> int:
        """Rows the gaps and headers take at the drawn width."""
        prepared = self._lines(self.content_size.width).prepared_blocks
        return sum(block.height for block in prepared[: len(self.leading)])

    def pinned(self, row: int) -> tuple[Divider, ...]:
        """The headers to pin over the window's top row, which is `row` of this message: once
        the last header's first row is above it, as history pins (`TranscriptFragment.sticky_header`)."""
        prepared = self._lines(self.content_size.width).prepared_blocks[: len(self.leading)]
        return self.headers if row > sum(block.height for block in prepared[:-1]) else ()

    def decorate_line(self, strip: Strip, y: int) -> Strip:
        strip = super().decorate_line(strip, y)
        return self.paint_effects(strip, self.effect_frame(NEW_MESSAGE)) if y < self.leading_height else strip

    @on(Mount)
    def on_mount(self) -> None:
        if self.fresh:
            # Once: a message moved to another parent is not a new message.
            self.fresh = False
            self.run_effect(NEW_MESSAGE)


class AgentActivityDivider(ConversationBlock, CommitParticipant, CategorizedBlock, ConversationLineBlock):
    """The shared activity-group row, filtered with the activity that follows it."""

    ALLOW_SELECT = False

    def __init__(self, category: type[MessageCategory], source: Widget) -> None:

        super().__init__(AgentActivityPresentation.group[0])
        self._category = category
        self.source = source

    @property
    def commit_claim(self):
        return block_claim(self.source)

    @property
    def message_category(self) -> type[MessageCategory]:
        return self._category
