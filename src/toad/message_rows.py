"""A message on the bus as rows draw it.

A channel, a thread's saved history and a message being sent all draw one
through this: a header rule carrying "sender → destination · time", whose
names open the thread or channel they name, then the text in one of two
styles. The cursor's menu on a message opens the same names from the
keyboard. Nothing here imports a terminal library.
"""

from __future__ import annotations

import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from functools import cached_property
from typing import ClassVar

from agent_comms.messaging.display_references import NoHistorySource
from agent_comms.messaging.channel_targets import (
    ChannelTarget,
    CommandTarget,
    ThreadTarget,
)
from agent_comms.messaging.history_source import HistorySource
from agent_comms.messaging.messages import Message
from agent_comms.messaging.routing import MessageRoute
from agent_comms.nominal.declared_choice import DeclaredChoice, TitledChoice
from agent_comms.storage.recorded_time import EventTime, RecordedEventTime, UnrecordedEventTime
from metaclass_registry.mro_dispatch import handles
from rich.cells import cell_len

from toad.client.message_file_links import FileReader
from toad.client.structured_context import has_structured_tags, parse_structured_text
from toad.core.projection import MroProjection
from toad.inline_spans import inline_spans
from toad.client.line_blocks import (
    Divider,
    HeaderAge,
    IncomingRole,
    LineBlock,
    LineLink,
    LineRole,
    MutedRole,
    MarkdownBody,
    NameRole,
    NoBar,
    OpenHistoricalTarget,
    OpenTarget,
    OutgoingRole,
    Span,
    Spans,
    TextSelectionSource,
)


class MessageClock:
    """When a displayed message happened, independent of its native divider."""

    fresh: ClassVar[bool] = False
    timestamp: float

    @property
    def event_time(self) -> EventTime:
        """The time a divider records for this message."""
        return EventTime.capture(self.timestamp)

    def display(self) -> tuple[str, str]:
        """The time as drawn, and the time with its zone for a tooltip."""
        local = time.localtime(self.timestamp)
        return time.strftime("%Y-%m-%d %H:%M:%S", local), time.strftime("%Y-%m-%d %H:%M:%S %Z", local)


class LiveMessageClock(MessageClock):
    fresh = True

    @property
    def timestamp(self) -> float:
        return time.time()


@dataclass(frozen=True)
class RecordedMessageClock(MessageClock):
    timestamp: float


class LineRoom(ABC):
    """How much of a divider's title one line holds, in its frontend's own measure: terminal
    cells for Textual, pixels for Qt."""

    @abstractmethod
    def fits(self, spans: tuple[Span, ...]) -> bool: ...

    def wrapped(self, spans: tuple[Span, ...]) -> tuple[tuple[Span, ...], ...]:
        """The title as rows that fit, broken after a space, as a terminal wraps a divider's
        title; each piece keeps its span's role and link, and a word too long stands alone."""
        rows: list[tuple[Span, ...]] = []
        row: tuple[Span, ...] = ()
        for span in spans:
            for word in re.findall(r"\S*\s*", span.text)[:-1] or [span.text]:
                piece = replace(span, text=word)
                if row and not self.fits((*row, piece)):
                    rows.append(row)
                    row = ()
                row = (*row, piece)
        return (*rows, row)


@dataclass(frozen=True)
class CellRoom(LineRoom):
    """A divider line measured in terminal cells, shared by every monospace frontend."""

    width: int

    def fits(self, spans: tuple[Span, ...]) -> bool:
        return sum(cell_len(span.text) for span in spans) <= max(1, self.width - 8)


class DividerTime(MroProjection[tuple[tuple[Span, ...], ...]]):
    """A recorded divider shows its time beside the title, or below it when they do not fit
    on one line; an unrecorded one shows none. Each group is one line of the divider."""

    @handles(RecordedEventTime)
    def recorded(self, time: RecordedEventTime, spans: tuple[Span, ...], room: LineRoom, age: HeaderAge):
        shown = age.worded(RecordedMessageClock(time.at).display()[0])
        timed = (*spans, Span(f" · {shown}"))
        return (timed,) if room.fits(timed) else (spans, (Span(shown),))

    @handles(UnrecordedEventTime)
    def unrecorded(self, time: UnrecordedEventTime, spans: tuple[Span, ...], room: LineRoom, age: HeaderAge):
        return (spans,)


DIVIDER_TIME = DividerTime()


class ThreadLink(MroProjection[LineLink]):
    """A thread name opens the live thread, or the thread as the history that recorded the message."""

    @handles(NoHistorySource)
    def live(self, source: NoHistorySource, name: str) -> LineLink:
        return OpenTarget(name)

    @handles(HistorySource)
    def recorded(self, source: HistorySource, name: str) -> LineLink:
        return OpenHistoricalTarget(name, source.key)


THREAD_LINK = ThreadLink()


class MessageFileReader(MroProjection[FileReader]):
    """Whose read a message's files are, from where it was sent: a channel message is read in
    its channel; a direct message in its own DM, as its sender. The reader is not always a
    participant: #any shows DMs between two other threads, and naming the reader's DM with
    the sender there was refused, failing the whole page (2026-11-18)."""

    @handles(ChannelTarget)
    def channel(self, target: ChannelTarget, row: MessageRow) -> FileReader:
        return FileReader(target.name, row.reader)

    @handles(ThreadTarget)
    def direct(self, target: ThreadTarget, row: MessageRow) -> FileReader:
        return FileReader(target.name, row.message.sender)


MESSAGE_FILE_READER = MessageFileReader()


class RouteHeader(ABC):
    """Who said it to whom, and when: the one header every message draws, whether it went
    over the bus or was written in a thread's own session."""

    @property
    @abstractmethod
    def route(self) -> MessageRoute: ...

    @property
    @abstractmethod
    def outgoing(self) -> bool:
        """Whether the thread whose history this is said it."""

    timestamp: float
    """When it was said: a stored field on a thread's own text, the message's on a bus row."""

    @property
    def role(self) -> type[LineRole]:
        return OutgoingRole if self.outgoing else IncomingRole

    def name(self, target: str, role: type[LineRole] = NameRole) -> Span:
        """A thread or channel name that opens what it names."""
        return Span(target, role, OpenTarget(target))

    def sender_spans(self) -> tuple[Span, ...]:
        return (self.name(self.route.sender, self.role),)

    @cached_property
    def header(self) -> Divider:
        sender = self.sender_spans()
        targets: list[Span] = []
        for index, target in enumerate(self.route.targets):
            if index:
                targets.append(Span(", "))
            targets.append(self.name(target))
        if not targets:
            spans = sender
        elif self.outgoing:
            spans = sender + (Span(" ──> ", self.role),) + tuple(targets)
        else:
            spans = tuple(targets) + (Span(" <── ", self.role),) + sender
        return Divider(spans, self.role, EventTime.capture(self.timestamp))


@dataclass(frozen=True)
class OwnedRouteHeader(RouteHeader):
    """A session-local header carrying the owning thread name and timestamp."""

    owner: str
    timestamp: float


@dataclass(frozen=True)
class SessionText(OwnedRouteHeader):
    """Text a thread wrote in its own session and did not send: headed by the thread and the
    time, with no recipient, since only a bus message was delivered to anyone."""

    outgoing: ClassVar[bool] = True

    @property
    def route(self) -> MessageRoute:
        return MessageRoute(self.owner, ())


class SessionInputHeader(RouteHeader):
    """Incoming session input header: incoming direction and muted `input` sender span."""

    outgoing: ClassVar[bool] = False

    def sender_spans(self) -> tuple[Span, ...]:
        return (Span("input", MutedRole),)


@dataclass(frozen=True)
class SessionInput(SessionInputHeader, OwnedRouteHeader):
    """Input to a thread's own session that did not come over the bus: typed, a harness
    notification or a delivered prompt. The header says only what is known: it is input."""

    @property
    def route(self) -> MessageRoute:
        return MessageRoute("", (self.owner,))


@dataclass(frozen=True)
class UnboundSessionText(RouteHeader):
    """Text from an agent session no thread on the bus is bound to: there is no thread name
    to give, so the header says it is the agent's."""

    timestamp: float
    outgoing: ClassVar[bool] = True

    @property
    def route(self) -> MessageRoute:
        return MessageRoute("", ())

    def sender_spans(self) -> tuple[Span, ...]:
        return (Span("agent", self.role),)


@dataclass(frozen=True)
class UnboundSessionInput(SessionInputHeader, UnboundSessionText):
    """Input to an agent session no thread on the bus is bound to."""


class Speaker(ABC):
    """Whose session a row's text comes from, as its header names it."""

    @abstractmethod
    def text(self, timestamp: float) -> RouteHeader:
        """The header of text the session's agent wrote."""

    @abstractmethod
    def input(self, timestamp: float) -> RouteHeader:
        """The header of input given to the session."""


@dataclass(frozen=True)
class ThreadSpeaker(Speaker):
    """A session that is a thread on the bus: its text is the thread's."""

    owner: str

    def text(self, timestamp: float) -> RouteHeader:
        return SessionText(self.owner, timestamp)

    def input(self, timestamp: float) -> RouteHeader:
        return SessionInput(self.owner, timestamp)


@dataclass(frozen=True)
class UnboundSpeaker(Speaker):
    """An agent session no thread on the bus is bound to."""

    def text(self, timestamp: float) -> RouteHeader:
        return UnboundSessionText(timestamp)

    def input(self, timestamp: float) -> RouteHeader:
        return UnboundSessionInput(timestamp)


@dataclass(frozen=True)
class MessageRow(RouteHeader, MroProjection[LineLink]):
    """One message: who sent it to whom, when, its text, and whether the reader's thread sent it."""

    message: Message
    reader: str

    @property
    def route(self) -> MessageRoute:
        return MessageRoute(self.message.sender, (self.message.target,))

    @property
    def text(self) -> str:
        return self.message.body

    @property
    def timestamp(self) -> float:
        return self.message.timestamp

    @property
    def outgoing(self) -> bool:
        return self.message.sender == self.reader

    def name(self, target: str, role: type[LineRole] = NameRole) -> Span:
        """A thread or channel name that opens what it names, as the history that recorded
        the message knows it."""
        identity = CommandTarget.named(target)
        return Span(target, role, self.project_value(identity))

    @handles(ThreadTarget)
    def thread_link(self, target: ThreadTarget) -> LineLink:
        return THREAD_LINK.project_value(self.message.history_source, target.name)

    @handles(ChannelTarget)
    def channel_link(self, target: ChannelTarget) -> LineLink:
        return OpenTarget(target.name)

    @property
    def file_reader(self) -> FileReader:
        """The read this message's files are listed and fetched under."""
        return MESSAGE_FILE_READER.project_value(CommandTarget.named(self.message.target), self)

    @property
    def sender(self) -> LineLink:
        """What opens the thread that sent the message."""
        return self.name(self.route.sender).link

    @property
    def route_text(self) -> str:
        return self.header.label


@dataclass(frozen=True)
class WireBody(TextSelectionSource, LineBlock):
    """Where a message came from stays with the message, not with a theme or paragraph."""

    row: MessageRow
    text: str
    bar: ClassVar[type[LineRole]] = NoBar

    @abstractmethod
    def prepare(self, context) -> LineBlock: ...

    def prepared_in(self, links) -> LineBlock:
        """This body as its style lays it out, linked through the names its message's source
        knows: what every frontend paints in its place."""
        return self.prepare(links.for_source(self.row.message.history_source))


class InlineWireBody(WireBody):
    def prepare(self, context):
        return Spans(inline_spans(self.text, context))


class MarkdownWireBody(WireBody):
    @property
    def bar(self):
        return self.row.role

    def prepare(self, context):
        return MarkdownBody(self.text, bar=self.bar)


_LEADING_BLANK_LINES = re.compile(r"^(?:[ \t]*\r?\n)+")


class WireMessageStyle(DeclaredChoice, affix="MessageStyle"):
    """How a message's own text is laid out under its header: a conversation tab opens in
    the style `ConversationUiSettings.message_style` names, in every frontend."""

    def body(self, row: MessageRow, text: str) -> tuple[LineBlock, ...]:
        text = _LEADING_BLANK_LINES.sub("", text)
        if has_structured_tags(text, allow_unclosed=False):
            blocks = tuple(
                block
                for part in parse_structured_text(text, allow_unclosed=False)
                for block in part.wire_blocks(row, self.body_type)
            )
            if blocks:
                return blocks
        return (self.body_type(row, text),)

    @abstractmethod
    def next(self) -> WireMessageStyle: ...

    @abstractmethod
    def clipboard(self, row: MessageRow) -> str:
        """What copying a message drawn in this style gives."""


class IrcMessageStyle(TitledChoice, WireMessageStyle):
    """Inline-formatted text as one wrapped paragraph."""

    title = "IRC lines"

    body_type = InlineWireBody

    def next(self):
        return MarkdownMessageStyle()

    def clipboard(self, row):
        return f"{row.route_text}: {row.text}"


class MarkdownMessageStyle(TitledChoice, WireMessageStyle):
    """The same inline links, laid out as Markdown beside a bar."""

    title = "Markdown beside a bar"

    body_type = MarkdownWireBody

    def next(self):
        return IrcMessageStyle()

    def clipboard(self, row):
        return row.text
