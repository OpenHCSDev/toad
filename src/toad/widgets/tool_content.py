"""The shared line-block view for live tool details and permission previews."""
from textual.strip import Strip
from toad.block_content import SelectsSource
from toad.block_navigation import AtomicBlock
from toad.native_style import AutoHeight
from toad.client.line_blocks import LineBlock
from toad.widgets.linked_rows import HorizontalRows, ReferenceRendering, selection_painted
from toad.widgets.rich_line_renderer import Lines
from toad.widgets.styled_rows import StyledRows


class ToolContent(
    SelectsSource,
    AtomicBlock,
    AutoHeight,
    StyledRows,
    ReferenceRendering,
    HorizontalRows,
):
    """One live details widget painting the parts' canonical line blocks."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.overflow_x = "auto"
        self.styles.overflow_y = "hidden"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.blocks: tuple[LineBlock, ...] = ()

    def layout_extent(self, lines: Lines) -> tuple[int, ...]:
        """Horizontal tool output owns its scrollable width as well as its height."""
        return lines.height, lines.content_width

    def styled_blocks(self) -> tuple[LineBlock, ...]:
        return self.blocks

    def update(self, blocks: tuple[LineBlock, ...]) -> None:
        if blocks != self.blocks:
            self.blocks = blocks
            self.restyle()

    def painted_row(self, strip: Strip, y: int) -> Strip:
        return selection_painted(self, strip, y)

    def get_clipboard_text(self) -> str:
        return "\n".join(block.selection_text for block in self.blocks)
