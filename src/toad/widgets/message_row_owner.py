"""A live message's header is drawn by its headed body, independent of publication."""

from __future__ import annotations

from textual.widget import Widget

from toad.client.line_blocks import Divider
from toad.widgets.message_divider import HeadedBody


class MessageRowOwner(Widget):
    """A complete live message, not its header or another message-menu surface."""

    headed_body: HeadedBody

    def sticky_header(self, row: int) -> tuple[Divider, ...]:
        """The headers to pin over the window's top row, which is `row` of this message."""
        return self.headed_body.pinned(row)
