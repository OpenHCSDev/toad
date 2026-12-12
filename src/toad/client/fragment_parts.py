import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from typing import ClassVar

from agent_comms.execution.turn_item import NativeItemId
from agent_comms.messaging.message_reference import MessageReference
from agent_comms.messaging.sent_message import PublishedSentMessage
from agent_comms.messaging.surface_provider import CommsSurfaceProvider
from agent_comms.nominal.field_codec import ToolCallId
from agent_comms.transcript.transcript_events import TranscriptEvent
from toad.client.line_blocks import (
    Divider,
    Gap,
    LineBlock,
    LineLink,
    LineRole,
    Span,
    Summary,
    ToggleDetails,
)
from toad.client.message_file_links import MessageFileLink, file_chips
from toad.client.notification_status import (
    NotificationStatus,
    ShownFragment,
    UncheckedNotifications,
)
from toad.message_rows import MarkdownMessageStyle, WireMessageStyle


@dataclass(frozen=True, kw_only=True)
class Shown(ShownFragment):
    """What a reader chose about one drawn fragment."""

    details_open: bool = False
    collapsed: bool = False
    read_at: float = field(default_factory=time.time)
    """The clock reading its headers' ages are worded at; moving it on redraws only the
    fragments whose wording changed."""

    @property
    def layout_shape(self) -> tuple[object, ...]:
        """Structural display facets that affect block composition and row height."""
        return (self.collapsed, self.details_open)

    def preserves_height_from(self, previous: Shown) -> bool:
        """Whether moving from `previous` to `self` changes only clipped single-line status text."""
        return not self.collapsed and not self.details_open and self.layout_shape == previous.layout_shape

    def summary(self, title: str, role: type[LineRole], link: LineLink) -> Summary:
        """One clipped row whatever the title: state that arrives after layout
        (a notification answer) changes this text, never the fragment's height.
        The full text is behind the disclosure, which only the reader opens."""
        return Summary((Span(("▼ " if self.details_open else "▶ ") + title, role, link),))

    def toggled(self) -> Shown:
        return replace(self, details_open=not self.details_open)

    def toggled_collapsed(self) -> Shown:
        return replace(self, collapsed=not self.collapsed)


@dataclass(frozen=True, kw_only=True)
class MessageShown(Shown):
    """Style and Core's feedback for one bus message, in any conversation."""

    style: WireMessageStyle = field(default_factory=MarkdownMessageStyle)
    status: NotificationStatus = field(default_factory=UncheckedNotifications)

    @property
    def layout_shape(self) -> tuple[object, ...]:
        return (self.collapsed, self.details_open, self.style.body_type)


@dataclass(frozen=True, slots=True)
class PartPosition(ABC):
    # Ordinal within the source event, not another source-position counter.
    index: int = 0

    @property
    @abstractmethod
    def has_details(self) -> bool: ...

    @abstractmethod
    def notification_references(self, event: TranscriptEvent) -> tuple[MessageReference, ...]: ...

    @abstractmethod
    def status_blocks(self, shown: MessageShown, link: LineLink) -> tuple[LineBlock, ...]: ...

    @abstractmethod
    def outgoing_sources(self, publication: PublishedSentMessage): ...

    @abstractmethod
    def file_blocks(self, links: tuple[MessageFileLink, ...]) -> tuple[LineBlock, ...]:
        """The chips of the message's files; only the part carrying its status draws them."""

    def surfaces(self, providers: tuple[CommsSurfaceProvider, ...]) -> tuple[CommsSurfaceProvider, ...]:
        """Only the final part borrows the message's live displays."""
        return ()

    def draw_divider(self, consumer, divider: Divider) -> None:
        """A message's first part draws its header; later parts draw none."""
        consumer.blocks.append(divider)
        consumer.header_end = consumer.header_end or len(consumer.blocks)

    def leading(self, header: Divider) -> tuple[LineBlock, ...]:
        return (Gap(), header)

    def starts_activity(self, observed: bool) -> bool:
        """Only a message's first part opens the agent activity it starts."""
        return observed

    @staticmethod
    def sequence(count: int) -> tuple[PartPosition, ...]:
        """The positions of a source split into `count` parts, head first and status-bearing last.

        An empty source has no parts and so no positions."""
        if count < 2:
            return (OnlyPart(index=0),)[:count]
        return (HeadInnerPart(index=0), *(LaterInnerPart(index=index) for index in range(1, count - 1)),
                LaterLastPart(index=count - 1))


class LaterPart(PartPosition):
    """A part after the first: the header was drawn above it, so it draws none and starts nothing."""

    __slots__ = ()

    def draw_divider(self, consumer, divider: Divider) -> None:
        pass

    def leading(self, header: Divider) -> tuple[LineBlock, ...]:
        return ()

    def starts_activity(self, observed: bool) -> bool:
        return False


class LastPart(PartPosition):
    __slots__ = ()
    has_details = True

    def notification_references(self, event):
        return (event.source,)

    def status_blocks(self, shown: MessageShown, link: LineLink):
        return shown.status.blocks(shown, link)

    def outgoing_sources(self, publication: PublishedSentMessage):
        return (publication.reference,)

    def file_blocks(self, links: tuple[MessageFileLink, ...]) -> tuple[LineBlock, ...]:
        return file_chips(links)

    def surfaces(self, providers: tuple[CommsSurfaceProvider, ...]) -> tuple[CommsSurfaceProvider, ...]:
        return providers


class InnerPart(PartPosition):
    __slots__ = ()
    has_details = False

    def notification_references(self, event: TranscriptEvent):
        return ()

    def status_blocks(self, shown: MessageShown, link: LineLink):
        return ()

    def outgoing_sources(self, publication: PublishedSentMessage):
        return ()

    def file_blocks(self, links: tuple[MessageFileLink, ...]) -> tuple[LineBlock, ...]:
        return ()


class OnlyPart(LastPart):
    """A message in one part: it draws the header and carries the status."""

    __slots__ = ()


class HeadInnerPart(InnerPart):
    __slots__ = ()


class LaterInnerPart(LaterPart, InnerPart):
    __slots__ = ()


class LaterLastPart(LaterPart, LastPart):
    __slots__ = ()


@dataclass(frozen=True)
class EventSourceKey:
    """One kind of transcript event at its recorded source position and its ordinal in that record.

    One record can hold several events of one kind at one position (a Pi reply's
    thinking parts around a tool call); Core numbers a record's events, so the
    ordinal tells them apart (TranscriptEvent.ordinal).
    """

    event_type: type[TranscriptEvent]
    position: int | NativeItemId
    ordinal: int


@dataclass(frozen=True)
class FragmentKey:
    """A source occurrence and its text part, unchanged by page serialization."""

    source: EventSourceKey | ToolCallId
    part: int


@dataclass(frozen=True)
class FragmentToggle(ToggleDetails, declared_name=None):
    """A disclosure link targeting one fragment occurrence (and any split parts sharing its source identity)."""

    key: FragmentKey

    @abstractmethod
    def toggled_shown(self, target: Shown, current: Shown) -> Shown:
        """The replacement `Shown` for `current` when `target` is toggled."""


@dataclass(frozen=True)
class FragmentDetails(FragmentToggle):
    """A disclosure names its original source occurrence, never a pointer position."""

    def toggled_shown(self, target: Shown, current: Shown) -> Shown:
        return replace(current, details_open=not target.details_open)


@dataclass(frozen=True)
class FragmentCollapse(FragmentToggle):
    """A message header disclosure: collapses or expands all parts of one message."""

    touch_priority: ClassVar[int] = 0

    def toggled_shown(self, target: Shown, current: Shown) -> Shown:
        return replace(current, collapsed=not target.collapsed)
