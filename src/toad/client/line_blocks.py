"""What a committed transcript fragment shows, independent of any frontend.

A fragment becomes a few line blocks. Blocks carry text and semantic roles;
a frontend maps roles to its own styles and renders the blocks. Nothing here
imports a terminal or rendering library.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from functools import cached_property, lru_cache
from typing import ClassVar, Self
from urllib.parse import quote, unquote

from metaclass_registry.declared_family import DeclaredFamily
from rich.cells import cell_len, set_cell_size
from markdown_it.token import Token

from agent_comms.messaging.display_references import DisplayReference
from agent_comms.messaging.surface_provider import CommsSurfaceProvider
from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.storage.elapsed import Elapsed
from agent_comms.storage.recorded_time import EventTime, RecordedEventTime, UnrecordedEventTime
from metaclass_registry.mro_dispatch import handles
from toad.core.projection import MroProjection
from ui_theme.scheme import (
    AccentColour,
    ErrorColour,
    ForegroundColour,
    MutedColour,
    PrimaryColour,
    SecondaryColour,
    SuccessColour,
    ThemeColour,
    WarningColour,
)


class LineRole(DeclaredFamily, affix="Role"):
    """The meaning of a piece of text, and the theme colour it is drawn in."""

    colour: ClassVar[type[ThemeColour]] = ForegroundColour
    italic: ClassVar[bool] = False
    bold: ClassVar[bool] = False
    underline: ClassVar[bool] = False
    diff_marker: ClassVar[str] = " "
    # The mark a block drawn with this role as its bar starts each row with.
    bar_mark: ClassVar[str] = "▌ "
    background_tint: ClassVar[float] = 0

    @classmethod
    def gutter(cls) -> type[LineRole]:
        """The role a diff line's numbers are drawn in: a changed line's own."""
        return cls

    @classmethod
    def linked(cls) -> type[LineRole]:
        """The role text in this role is drawn in when it leads somewhere: its own."""
        return cls


class NoBar(LineRole):
    """A block drawn without a bar: its rows start with nothing."""

    bar_mark = ""


class TextRole(LineRole):
    """Ordinary message text."""

    @classmethod
    def gutter(cls) -> type[LineRole]:
        return MutedRole

    @classmethod
    def linked(cls) -> type[LineRole]:
        return UrlRole


class MutedRole(LineRole):
    """Secondary text: summaries, collapsed disclosures."""

    colour = MutedColour


class ThinkingRole(MutedRole):
    """Visible reasoning stays muted and italic, distinct from tool success."""

    italic = True


class UserRole(LineRole):
    # A user message, live (UserInput) or committed, is a Body with this bar.
    colour = SecondaryColour


class AgentRole(LineRole):
    colour = PrimaryColour


class ToolVerbRole(AgentRole):
    """The operation a tool performs, distinct from its argument."""

    bold = True


class ToolArgumentRole(LineRole):
    """The path, command or other argument shown by a tool."""


class ToolOutputRole(LineRole):
    """Output disclosed beneath a tool call."""

    colour = SecondaryColour


class SuccessRole(LineRole):
    colour = SuccessColour
    bold = True


class FailureRole(LineRole):
    colour = ErrorColour
    bold = True


class AddedCodeRole(LineRole):
    """A reported added line, distinct from a tool's success status."""

    colour = SuccessColour
    diff_marker = "+"
    background_tint = .16


class RemovedCodeRole(LineRole):
    """A reported removed line, distinct from a failed tool."""

    colour = ErrorColour
    diff_marker = "−"
    background_tint = .16


class IncomingRole(LineRole):
    """A message received from another participant."""

    colour = AccentColour


class OutgoingRole(LineRole):
    """A message sent to another participant."""

    colour = SuccessColour


class GreenTextRole(LineRole):
    """A quoted line, drawn as greentext."""

    colour = SuccessColour


class NoticeRole(LineRole):
    colour = WarningColour


class StrongRole(LineRole):
    bold = True


class EmphasisRole(LineRole):
    italic = True


class NameRole(LineRole):
    """A thread or channel name."""

    colour = AccentColour


class MentionRole(NameRole):
    bold = True


class CodeRole(LineRole):
    colour = AccentColour


class CommandRole(LineRole):
    """A slash command's name, as typed or offered."""

    colour = SuccessColour


class UrlRole(LineRole):
    colour = AccentColour
    underline = True


class WorkingRole(LineRole):
    """Something still in progress."""

    colour = AccentColour


class LineLink(DeclaredFamily, affix="Link"):
    """What clicking a piece of text does; the widget that drew it opens each kind of link."""

    # Rich and Qt underline styling for text that leads somewhere.
    rich_underline: ClassVar[bool | None] = True
    css_text_decoration: ClassVar[str] = "underline"
    # The transport prefix of the Markdown href that carries a link through a string-only boundary.
    href_scheme: ClassVar[str] = "toad-link:"
    # Higher-priority links (names, URLs, files) win over header collapse within touch slop.
    touch_priority: ClassVar[int] = 1

    async def copy_menu(self, widget, event):
        return False

    def text_role(self, role: type[LineRole]) -> type[LineRole]:
        """Text that leads somewhere is drawn in its role's linked form."""
        return role.linked()

    def heading_role(self, role: type[LineRole], rule: type[LineRole]) -> type[LineRole]:
        """In a divider's title, text that leads somewhere keeps its own role."""
        return role

    def otherwise(self, fallback: Callable[[], LineLink]) -> LineLink:
        """A link found stands; text that leads nowhere takes the fallback."""
        return self

    @property
    def encoded_href(self) -> str:
        """Encode only for a dependency's string-only action boundary."""
        return _encoded_link_href(self)

    def inline_tokens(self, content):
        return (Token("link_open", "a", 1, attrs={"href": LinkHref.capture(self)}),
                content, Token("link_close", "a", -1))

    @classmethod
    def from_href(cls, href: str) -> LineLink:
        if not href.startswith(cls.href_scheme):
            raise ValueError("Expected a resolved Markdown action")
        return FieldCodec.decode(cls, json.loads(unquote(href.removeprefix(cls.href_scheme))))


@lru_cache(maxsize=2048)
def _encoded_link_href(link: LineLink) -> str:
    return link.href_scheme + quote(json.dumps(FieldCodec.encode(link)), safe="")


class PlainInlineLink(LineLink, declared_name=None):
    """Line links that emit no inline Markdown link tokens."""

    def inline_tokens(self, content: Token) -> tuple[Token, ...]:
        return ()


class UnunderlinedLink(LineLink, declared_name=None):
    """A link (or plain text) drawn without underline decoration."""

    rich_underline = None
    css_text_decoration = "none"


@dataclass(frozen=True)
class NoLink(PlainInlineLink, UnunderlinedLink):
    """Text that leads nowhere: a frontend draws it plain and gives it no action.

    Two of them mean the same thing, including copies a render worker sends back.
    """

    def text_role(self, role: type[LineRole]) -> type[LineRole]:
        return role

    def heading_role(self, role: type[LineRole], rule: type[LineRole]) -> type[LineRole]:
        """Plain title text is drawn in the divider's own role."""
        return rule

    def otherwise(self, fallback: Callable[[], LineLink]) -> LineLink:
        return fallback()


NO_LINK = NoLink()


class LinkHref(str):
    """Keep the typed action through Rich's str(href); Textual uses the encoded string.

    Rich's Markdown unconditionally calls str() and then retains the resulting
    value in Style.link. Returning this string preserves the action without a
    second parser or a per-render lookup table. Pickle carries the same value.
    """
    def __new__(cls, value, target):
        href = super().__new__(cls, value)
        href.target = target
        return href

    @classmethod
    def capture(cls, target):
        return cls(target.encoded_href, target)

    def __str__(self):
        return self

    def __getnewargs__(self):
        return (super().__str__(), self.target)


@dataclass(frozen=True)
class OpenTarget(LineLink):
    """Open a thread or channel."""

    target: str


@dataclass(frozen=True)
class OpenHistoricalTarget(LineLink):
    """Open a thread as an attached history source recorded it."""

    target: str
    source: str


@dataclass(frozen=True)
class OpenReference(LineLink):
    """Core's exact display identity, not a delivery mention."""

    reference: DisplayReference


@dataclass(frozen=True)
class ToggleDetails(UnunderlinedLink):
    """Show or hide the details of the fragment this is drawn in."""


@dataclass(frozen=True)
class StyledText:
    """Text paired with its semantic line role."""

    text: str
    role: type[LineRole] = TextRole


@dataclass(frozen=True)
class Span(StyledText):
    """A run of text with one meaning, optionally clickable."""

    link: LineLink = NO_LINK


class LineBlock:
    """One visual part of a fragment."""

    @property
    def surface_providers(self) -> tuple[CommsSurfaceProvider, ...]:
        """Live readers opened by the viewport, never by a render worker."""
        return ()

    def header_collapse_link(self, collapse):
        return None
    """Whether tapping this block toggles the enclosing message's collapse link."""

    def inline_html(self, renderer) -> str | None:
        """Render lightweight non-Markdown blocks directly in-process without a worker-pool
        round-trip; non-inline blocks return ``None``."""
        return None

    def recompose_for_width(self, existing_html: str, renderer) -> str | None:
        """Reuse already-rendered HTML at a new layout width when this block's HTML is
        width-independent; width-sensitive subclasses override."""
        return existing_html

    can_render_inline: ClassVar[bool] = False
    """Whether this block renders directly on the warm in-process renderer without a worker round-trip."""

    @property
    def retained_bytes(self) -> int:
        """Record plus Unicode payload; not a census of shared theme objects."""
        return 64 + 4 * len(self.selection_text)

    def prepared_rows[RowsT](self, width: int, draw: Callable[[LineBlock], RowsT]) -> RowsT:
        return draw(self)

    def summary_fits(self, fit: SummaryFit, cells: int) -> tuple[tuple[Summary, tuple[Span, ...]], ...]:
        """Measurements this block needs before leaving the native font owner."""
        return ()

    def standalone_cache_key(self, row_key, index: int, shared_key: Callable[[LineBlock], object]):
        """Cache key when measuring this leading block on its own: `(row_key, index)` unless
        a subclass declares value-keyed sharing across rows and pinned headers."""
        return (row_key, index)

    @property
    def selection_text(self) -> str:
        return ""


@dataclass(frozen=True)
class SurfaceBlock(LineBlock):
    """A structured live display at its position among the message's blocks."""

    provider: CommsSurfaceProvider

    @property
    def surface_providers(self) -> tuple[CommsSurfaceProvider, ...]:
        return (self.provider,)


class SharedStandaloneBlock(LineBlock):
    """A value-keyed leading block whose standalone layout is shared across rows and pinned headers."""

    def standalone_cache_key(self, row_key, index: int, shared_key: Callable[[LineBlock], object]):
        return shared_key(self)


class InlineLineBlock(LineBlock):
    """Lightweight non-Markdown block rendered directly on a warm in-process renderer."""

    can_render_inline = True

    def inline_html(self, renderer) -> str:
        return renderer.html((self,))


class WidthSensitiveInlineBlock(InlineLineBlock):
    """Inline block whose HTML depends on layout width and recomposes in-process."""

    def recompose_for_width(self, existing_html: str, renderer) -> str:
        return self.inline_html(renderer)


class HeaderAge(ABC):
    """How long ago a header's message happened, as worded at one reading of the clock."""

    @abstractmethod
    def worded(self, stamp: str) -> str:
        """The header's time: the age first, then the full date."""

    @property
    @abstractmethod
    def changes_at(self) -> float:
        """The clock reading at which this wording goes stale."""


@dataclass(frozen=True)
class UnwordedAge(HeaderAge):
    """A header no clock reading has worded: an unrecorded time, or a divider outside a fragment."""

    def worded(self, stamp: str) -> str:
        return stamp

    @property
    def changes_at(self) -> float:
        return float("inf")


@dataclass(frozen=True)
class WordedAge(HeaderAge):
    elapsed: Elapsed

    def worded(self, stamp: str) -> str:
        return f"{self.elapsed.spoken()} · {stamp}"

    @property
    def changes_at(self) -> float:
        return self.elapsed.changes_at()


UNWORDED = UnwordedAge()


class AgeAt(MroProjection[HeaderAge]):
    """A recorded time has an age at a clock reading; an unrecorded one has none."""

    @handles(RecordedEventTime)
    def recorded(self, time: RecordedEventTime, reading: float) -> HeaderAge:
        return WordedAge(Elapsed.between(time.at, reading))

    @handles(UnrecordedEventTime)
    def unrecorded(self, time: UnrecordedEventTime, reading: float) -> HeaderAge:
        return UNWORDED


AGE_AT = AgeAt()


@dataclass(frozen=True)
class Divider(WidthSensitiveInlineBlock, SharedStandaloneBlock):
    """A rule carrying a title: who speaks, or who sent a message to whom.

    Title text without a link is drawn in the rule's role; a linked span keeps
    its own. The frontend formats the time.
    """

    def header_collapse_link(self, collapse):
        return collapse

    spans: tuple[Span, ...]
    role: type[LineRole]
    timestamp: EventTime = UnrecordedEventTime()
    rule_link: LineLink = NO_LINK
    age: HeaderAge = UNWORDED
    """The age the header says first; part of the block's value, so cached rows follow it."""

    def worded_at(self, reading: float) -> Divider:
        """This header with its age worded at `reading`."""
        return replace(self, age=AGE_AT.project_value(self.timestamp, reading))

    @classmethod
    def titled(cls, title: str, role: type[LineRole], timestamp: EventTime = UnrecordedEventTime()) -> Divider:
        return cls((Span(title),), role, timestamp)

    @property
    def label(self) -> str:
        return "".join(span.text for span in self.spans)

    @property
    def selection_text(self) -> str:
        return self.label


class TextSelectionSource:
    """Exposes its own ``text`` as selectable text."""

    @property
    def selection_text(self) -> str:
        return self.text


class TextLineBlock(TextSelectionSource, LineBlock):
    """A line block whose selectable text is its own ``text``."""


@dataclass(frozen=True)
class SpanText(TextLineBlock):
    """Text made of spans; subclasses decide whether it wraps or clips."""

    spans: tuple[Span, ...]

    @property
    def text(self) -> str:
        return "".join(span.text for span in self.spans)

    @classmethod
    def titled(cls, title: str, role: type[LineRole] = MutedRole) -> Self:
        return cls((Span(title, role),))


@dataclass(frozen=True)
class Spans(SpanText):
    """Wrapped text made of spans; line breaks in the text are kept."""

    @classmethod
    def from_lines(cls, lines: tuple[tuple[Span, ...], ...], indent: str = "") -> Spans:
        """One block out of lines of spans, each line starting at ``indent``."""
        drawn: list[Span] = []
        for index, line in enumerate(lines):
            if not line:
                continue
            first, *rest = line
            leading = indent if index == 0 else f"\n{indent}"
            drawn.append(replace(first, text=leading + first.text) if first.text else first)
            drawn.extend(rest)
        return cls(tuple(drawn))


@dataclass(frozen=True)
class SpanColumns(LineBlock):
    """Complete span cells flow into columns at the available drawing width.

    Unlike Spans, these breaks separate cells, not forced visual rows. Links
    and roles stay on their original spans however the frontend lays them out.
    """

    cells: tuple[tuple[Span, ...], ...]
    indent: int = 0

    @property
    def selection_text(self) -> str:
        return "\n".join("".join(span.text for span in cell) for cell in self.cells)


@dataclass(frozen=True)
class Summary(WidthSensitiveInlineBlock, SpanText):
    """One clipped row, followed by spans whose space is reserved first."""

    kept: tuple[Span, ...] = ()

    def summary_fits(self, fit: SummaryFit, cells: int) -> tuple[tuple[Summary, tuple[Span, ...]], ...]:
        return ((self, fit.fit(self, cells)),)

    @staticmethod
    def _clipped(text: str, width: int) -> str:
        """One source value flattened and clipped to ``width`` display cells."""
        flattened = " ".join(line.expandtabs(4) for line in text.splitlines() or [""])
        if width <= 0:
            return ""
        if cell_len(flattened) <= width:
            return flattened
        return set_cell_size(flattened, width - 1) + "…"

    @staticmethod
    def _clipped_by(text: str, width: float, measure: Callable[[str], float]) -> str:
        """One source value flattened and clipped so ``measure(result) <= width``."""
        flattened = " ".join(line.expandtabs(4) for line in text.splitlines() or [""])
        if width <= 0:
            return ""
        if measure(flattened) <= width:
            return flattened
        ellipsis = "…"
        budget = width - measure(ellipsis)
        if budget <= 0:
            return ellipsis if measure(ellipsis) <= width else ""
        low, high = 0, len(flattened)
        while low < high:
            mid = (low + high + 1) // 2
            if measure(flattened[:mid]) <= budget:
                low = mid
            else:
                high = mid - 1
        return flattened[:low] + ellipsis

    def fitted(self, width: int) -> tuple[Span, ...]:
        """The row at a monospace viewport width, with ``kept`` space reserved.

        Summary owns clipping rather than each frontend reinterpreting it: Textual and
        Qt both draw the same spans, roles and links, and neither can let a collapsed
        tool call widen its history viewport.
        """
        room = max(0, width - sum(cell_len(span.text) for span in self.kept))
        fitted: list[Span] = []
        for span in self.spans:
            text = self._clipped(span.text, room)
            room -= cell_len(text)
            fitted.append(replace(span, text=text))
        return (*fitted, *self.kept)

    def fitted_by(self, width: float, measure: Callable[[str], float]) -> tuple[Span, ...]:
        """The row fitted against a caller-supplied width measurer (e.g. Qt font pixels),
        with ``kept`` space reserved first."""
        room = max(0.0, width - sum(measure(span.text) for span in self.kept))
        fitted: list[Span] = []
        for span in self.spans:
            text = self._clipped_by(span.text, room, measure)
            room = max(0.0, room - measure(text))
            fitted.append(replace(span, text=text))
        return (*fitted, *self.kept)

    @property
    def text(self) -> str:
        return super().text + "".join(span.text for span in self.kept)



@dataclass(frozen=True)
class Gap(InlineLineBlock, SharedStandaloneBlock):
    """One blank line between messages."""


@dataclass(frozen=True)
class Body(TextLineBlock, StyledText):
    """Plain text, optionally marked by a bar in another role."""

    bar: type[LineRole] = NoBar

    @classmethod
    def muted(cls, text: str) -> Body:
        """Muted context or note body with a matching muted bar."""
        return cls(text, role=MutedRole, bar=MutedRole)

    @classmethod
    def tool_output(cls, text: str, *, bar: type[LineRole] = MutedRole) -> Body:
        """Plain tool output body with a left bar."""
        return cls(text, role=ToolOutputRole, bar=bar)

    def presentation(self) -> tuple[LineBlock, ...]:
        """A body used inside another block has no message separator."""
        return (self,)

    def prepare(self, markdown: Callable[[Body], LineBlock]) -> LineBlock:
        return self


class MarkdownBody(Body):
    def prepare(self, markdown: Callable[[Body], LineBlock]) -> LineBlock:
        return markdown(self)


@dataclass(frozen=True)
class CodeBody(MarkdownBody):
    """Source drawn as it is written, in a language's colours when the language is known.

    Its text is the source, so copying and selecting give the source; the fence that asks
    Markdown for those colours exists only while it is prepared.
    """

    language: str = ""

    def prepare(self, markdown: Callable[[Body], LineBlock]) -> LineBlock:
        ticks = "`" * max(3, 1 + max(map(len, re.findall("`+", self.text)), default=0))
        return markdown(MarkdownBody(f"{ticks}{self.language}\n{self.text}\n{ticks}",
                                     role=self.role, bar=self.bar))


class MessageBody(Body):
    """A message owns its separator."""

    def presentation(self) -> tuple[LineBlock, ...]:
        return (*super().presentation(), Gap())


class MarkdownMessageBody(MessageBody, MarkdownBody):
    """Message separation and Markdown preparation are independent capabilities."""

    @classmethod
    def thinking(cls, text: str) -> tuple[LineBlock, ...]:
        """Prepare collapsible thinking body blocks styled with ThinkingRole."""
        return cls(text, role=ThinkingRole, bar=ThinkingRole).presentation()


@dataclass(frozen=True)
class BlockPreparation:
    """One row's blocks as a render worker receives them: data only, with what its source
    retains. A frontend adds what styles them (Textual's line theme; Qt's scheme, links, diff
    settings and width in cells)."""

    blocks: tuple[LineBlock, ...]
    retained_bytes: int = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "retained_bytes", 256 + sum(block.retained_bytes for block in self.blocks))

    @cached_property
    def surface_slots(self) -> tuple[tuple[int, tuple[CommsSurfaceProvider, ...]], ...]:
        return tuple((index, providers) for index, block in enumerate(self.blocks)
                     if (providers := block.surface_providers))


class SummaryFit(ABC):
    """How a renderer fits a ``Summary`` block to the available viewport width."""

    @abstractmethod
    def fit(self, block: Summary, cells: int) -> tuple[Span, ...]: ...

    def prepared(self, blocks: tuple[LineBlock, ...], cells: int) -> PreparedSummaryFit:
        """Keep measured spans, not a live font callback, across a render transport."""
        return PreparedSummaryFit({summary: spans for block in blocks
                                   for summary, spans in block.summary_fits(self, cells)})


@dataclass(frozen=True)
class PreparedSummaryFit(SummaryFit):
    """Exact fits for one row width, measured before the worker sees its original blocks."""

    summaries: dict[Summary, tuple[Span, ...]]

    def fit(self, block: Summary, cells: int) -> tuple[Span, ...]:
        return self.summaries[block]


class CellSummaryFit(SummaryFit):
    """Fit in monospace display cells (worker-safe, without live font metrics)."""

    def fit(self, block: Summary, cells: int) -> tuple[Span, ...]:
        return block.fitted(cells)


CELL_SUMMARY_FIT = CellSummaryFit()


@dataclass(frozen=True)
class MeasuredSummaryFit(SummaryFit):
    """Fit directly against live font glyph advances in pixels."""

    pixel_width: float
    measure: Callable[[str], float]

    def fit(self, block: Summary, cells: int) -> tuple[Span, ...]:
        del cells
        return block.fitted_by(self.pixel_width, self.measure)
