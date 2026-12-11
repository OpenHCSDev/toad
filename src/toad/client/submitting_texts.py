"""The text still pending delivery, shared by queue presentation and submission."""

from __future__ import annotations

from dataclasses import dataclass
from typing import ClassVar

from agent_comms.execution.acp_extension import QueueItem
from toad.client.line_blocks import MutedRole, Span
from toad.client.notification_status import DetailLines


@dataclass(frozen=True)
class SubmittingTexts:
    """The view's own requests its destinations have not taken yet, as the composer lists them."""

    texts: tuple[str, ...]
    preview_limit: ClassVar[int] = 3

    @property
    def summary(self) -> tuple[str, ...]:
        texts = tuple(QueueItem.summarize(text) for text in self.texts)
        return (f"Submitting ({len(texts)}): " + " · ".join(texts[:self.preview_limit]),) if texts else ()

    @property
    def details(self) -> DetailLines:
        return tuple((Span(f"Submitting: {QueueItem.summarize(text)}", MutedRole),) for text in self.texts)

    @staticmethod
    def held_hint(count: int) -> str:
        """The one-word stand-in for the delivery preview while it is off: how many of the
        view's messages are still held, and nothing when none is."""
        return f"⧗ {count} held" if count else ""
