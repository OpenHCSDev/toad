from __future__ import annotations

from functools import cached_property

from agent_comms.ui_model.message_category import (
    MessageCategory,
)
from textual.app import ComposeResult
from textual.containers import VerticalGroup

from toad import response_delivery
from toad.block_navigation import CategorizedBlock, ChildBlockCursor, ConversationBlock
from toad.client.line_blocks import MarkdownMessageBody
from toad.commit_claims import LiveResponsePresentation
from toad.message_rows import LiveMessageClock, MessageClock, RouteHeader
from toad.native_style import RightMargin
from toad.widgets.message_divider import HeadedBody


class AgentResponse(
    RightMargin,
    ConversationBlock,
    LiveResponsePresentation,
    CategorizedBlock,
    VerticalGroup,
):
    """An agent's message: its headers, then its text drawn as prepared lines.

    Saved history that covers it replaces it (`SnapshotPresentation`).
    """

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.min_height = 1
        # Live message width keeps the right gutter history rows draw with.

    @property
    def message_category(self) -> type[MessageCategory]:
        return self._message_category

    def __init__(self, markdown: str | None = None, *, delivery: response_delivery.ResponseDelivery = response_delivery.UnroutedResponse(),
                 category: type[MessageCategory] | None = None,
                 headers: tuple[RouteHeader, ...] = (), clock: MessageClock = LiveMessageClock()) -> None:
        self._message_category = category or delivery.category
        super().__init__()
        self.body = HeadedBody(markdown or "", headers=tuple(header.header for header in headers),
                               clock=clock, body=MarkdownMessageBody)
        self.delivery = delivery

    def compose(self) -> ComposeResult:
        yield self.body

    async def append_fragment(self, fragment: str) -> None:
        self.loading = False
        self.body.append(fragment)

    async def finish_stream(self) -> None:
        """Appends draw as they arrive; there is no stream to flush."""

    @cached_property
    def block_cursor(self):
        return ChildBlockCursor(self)
