from __future__ import annotations

import json
from abc import ABC
from dataclasses import dataclass
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Awaitable, Callable, Iterable

from agent_comms.context_segments.native_messages import NativeMessages
from agent_comms.coordination.work import CoordinationWork
from agent_comms.execution.pi_payloads import (
    PiContent,
    PiMessage,
    TextContent,
    ThinkingContent,
    ToolCallContent,
)
from agent_comms.execution.turn_context import (
    ContextSegment,
    ContextSourceText,
    Provenance,
    SegmentManifest,
)
from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.working_memory.working_memory_questions import SpanAnswer
from metaclass_registry.mro_dispatch import handles
from toad.client.structured_context import (
    format_structured_detail,
    parse_context_sections,
)
from toad.client.structured_parts import (
    AnswerPart,
    StructuredPart,
    ThinkingPart,
    ToolCallPart,
    compact_preview,
)
from toad.core.projection import MroProjection


@dataclass(frozen=True)
class ContextNode(ABC):
    """Navigation coordinate and original reference, never context authority."""
    key: str

    @property
    def label(self) -> str:
        return "Context"

    def children(self) -> tuple[ContextNode, ...]:
        return ()

    def reader_path(self, key: str) -> tuple[ContextNode, ...]:
        """Resolve an addressed descendant through this original model family."""
        if key == self.key:
            return (self,)
        if key.startswith(self.key + "/"):
            for child in self.children():
                path = child.reader_path(key)
                if path:
                    return (self, *path)
        return ()

    def detail(self) -> str:
        return "No text recorded for this observation."

    def public_text(self) -> str:
        """Only original public content is searchable, never private reasoning."""
        return ""

    def _find_public(self, query: str):
        if query in self.public_text().casefold():
            yield self
        for child in self.children():
            yield from child._find_public(query)

    async def find(self, query: str, *, limit: int=100):
        """Search one observed tree in one worker, without a second text index."""
        def read():
            return tuple(islice(self._find_public(query), limit))

        for match in await CoordinationWork.run_worker(read):
            yield match

    @staticmethod
    def search_roots(current_roots: Callable[[], tuple[ContextNode, ...]]):
        return current_roots()

    def search_description(self) -> str:
        return "Current public context"

    def correction_answers(self):
        return ()

    async def correct(self, answer: type[SpanAnswer], worktree: Path):
        raise ValueError("This context source has no original annotation to correct")

    async def read(self):
        return await CoordinationWork.run_worker(self.detail)

    async def export(self, destination: Path) -> None:
        """Export this original observation; never overwrite a session/source file."""
        detail = await self.read()
        await CoordinationWork.run_worker(partial(self._write_export, destination, detail))

    @staticmethod
    def _write_export(destination: Path, detail: str) -> None:
        with destination.open("x", encoding="utf-8") as output:
            output.write(detail)


@dataclass(frozen=True)
class SelfSearchedNode(ContextNode):
    """A context node whose own subtree is its search scope and whose label names it."""

    def search_roots(self, current_roots):
        return (self,)

    def search_description(self):
        return self.label


@dataclass(frozen=True)
class ReferenceNode(SelfSearchedNode):
    source: Provenance
    read_source: Callable[[Provenance], Awaitable[ContextSourceText]]

    @property
    def label(self) -> str:
        return f"Source · {self.source.public_description()}"

    def detail(self):
        return self.source.public_description()

    def public_text(self):
        return self.source.public_description()

    async def read(self) -> str:
        original = await self.read_source(self.source)
        return f"{original.description}\n\n{original.text}"

    async def find(self, query: str, *, limit: int=100):
        original = await self.read_source(self.source)
        if query in original.text.casefold() or query in original.description.casefold():
            yield self


class SegmentNode(ContextNode):
    """A context node whose label comes from its declared ``segment``."""

    @property
    def label(self):
        return self.segment.public_description()


@dataclass(frozen=True)
class ReadableSegmentNode[SegmentT: SegmentManifest | ContextSegment](SegmentNode):
    """A segment node backed by a stored ``segment`` and ``read_source`` reader."""

    segment: SegmentT
    read_source: Callable[[Provenance], Awaitable[ContextSourceText]]

    def contributor_children(self, manifests: Iterable[SegmentManifest]) -> tuple[ContextNode, ...]:
        return tuple(
            ManifestNode(f"{self.key}/contributor/{i}", child, self.read_source)
            for i, child in enumerate(manifests)
        )

    def provenance_children(self) -> tuple[ContextNode, ...]:
        return tuple(
            ReferenceNode(f"{self.key}/source/{i}", source, self.read_source)
            for i, source in enumerate(self.segment.provenance)
        )


@dataclass(frozen=True)
class ManifestNode(ReadableSegmentNode[SegmentManifest]):
    def children(self):
        return (
            *self.contributor_children(self.segment.contributors),
            *self.provenance_children(),
        )

    def detail(self) -> str:
        return (f"{self.segment.kind.public_title()}\nEstimate: {self.segment.tokens:,} tokens\n"
                f"Original bytes: {self.segment.utf8_bytes:,}\n"
                f"Digest: {self.segment.sha256}\n\n"
                "This manifest records the request's sources and measurements, not its text. "
                "Current native base is not evidence of this earlier request's wording.")


@dataclass(frozen=True)
class StructuredSectionNode(SelfSearchedNode):
    """Collapsible structured section (thinking, `<ctx>`, tool call, certainty claim, answer)."""

    part: StructuredPart

    @property
    def label(self) -> str:
        return self.part.label

    def children(self) -> tuple[ContextNode, ...]:
        return tuple(
            StructuredSectionNode(f"{self.key}/{i}", child)
            for i, child in enumerate(self.part.children)
        )

    def detail(self) -> str:
        return self.part.detail()

    def public_text(self) -> str:
        return self.part.text


class PiMessageParts(MroProjection[tuple[StructuredPart, ...]]):
    """Decompose a `PiMessage`'s content parts into structured sections without `isinstance` chains."""

    @handles(ThinkingContent)
    def thinking(self, part: ThinkingContent) -> tuple[StructuredPart, ...]:
        return (ThinkingPart.from_text(part.thinking),) if part.thinking.strip() else ()

    @handles(TextContent)
    def text(self, part: TextContent) -> tuple[StructuredPart, ...]:
        if not part.text.strip():
            return ()
        structured = parse_context_sections(part.text)
        return structured if structured else (AnswerPart(part.text.strip()),)

    @handles(ToolCallContent)
    def tool_call(self, part: ToolCallContent) -> tuple[StructuredPart, ...]:
        return (ToolCallPart.from_call(part.name, part.arguments),)

    @handles(PiContent)
    def other(self, part: PiContent) -> tuple[StructuredPart, ...]:
        return ()


PI_MESSAGE_PARTS = PiMessageParts()


@dataclass(frozen=True)
class NativeSegmentNode(ReadableSegmentNode[ContextSegment]):
    def children(self):
        structured = tuple(
            StructuredSectionNode(f"{self.key}/section/{i}", part)
            for i, part in enumerate(parse_context_sections(self.public_text()))
        )
        return (
            *structured,
            *self.contributor_children(self.segment.contributor_manifests()),
            *self.provenance_children(),
        )

    def detail(self) -> str:
        sources = "\n\n".join(
            source.public_description()
            for source in self.segment.provenance
        )
        body = format_structured_detail(self.public_text())
        return f"{self.label}\n\n{body}\n\nSources:\n{sources}"

    def public_text(self):
        return self.segment.public_text()


@dataclass(frozen=True)
class NativeMessageNode(NativeSegmentNode):
    message: PiMessage
    position: int

    def structured_parts(self) -> tuple[StructuredPart, ...]:
        if self.message.parts:
            return tuple(
                section
                for part in self.message.parts
                for section in PI_MESSAGE_PARTS.project_value(part)
            )
        return parse_context_sections(self.message.text)

    def children(self):
        parts = self.structured_parts()
        if not parts or (len(parts) == 1 and parts[0].collapses_solo_in_tree()):
            return ()
        return tuple(
            StructuredSectionNode(f"{self.key}/part/{i}", part)
            for i, part in enumerate(parts)
        )

    @property
    def label(self) -> str:
        parts = self.structured_parts()
        preview = compact_preview(self.message.text, 72)
        if preview:
            tags = [title for part in parts for title in part.badge_titles]
            tag_summary = f"{' · '.join(dict.fromkeys(tags))} · " if tags else ""
            summary = f"{tag_summary}{preview}"
        elif parts:
            summary = compact_preview(" · ".join(part.label for part in parts[:2]), 84)
        else:
            summary = "no public text"
        return (
            f"{self.segment.declared_name.replace('_', ' ')} · "
            f"{self.message.declared_name} {self.position + 1} · {summary}"
        )

    def public_text(self):
        message = self.message
        tool_text = "\n".join(json.dumps(FieldCodec.encode(call), ensure_ascii=False,
                                        indent=2) for call in message.tool_calls)
        return "\n".join(filter(None, (message.text, tool_text)))

    def detail(self):
        message = self.message
        parts = self.structured_parts()
        if parts:
            body = "\n\n".join(part.detail() for part in parts)
        else:
            body = self.public_text()
        usage = ("Provider usage on this original message:\n" + json.dumps(
            FieldCodec.encode(message.usage), ensure_ascii=False, indent=2)
            if message.usage is not None else "")
        sections = [self.label, body]
        if usage:
            sections.append(usage)
        return "\n\n".join(section for section in sections if section)


class SegmentNodes(MroProjection[NativeSegmentNode]):
    def __init__(self, key: str, read_source: Callable[[Provenance], Awaitable[ContextSourceText]]) -> None:
        self.key, self.read_source = key, read_source

    @handles(ContextSegment)
    def segment(self, segment: ContextSegment) -> NativeSegmentNode:
        return NativeSegmentNode(self.key, segment, self.read_source)

    @handles(NativeMessages)
    def messages(self, segment) -> NativeSegmentNode:
        return NativeMessagesNode(self.key, segment, self.read_source)


@dataclass(frozen=True)
class NativeMessagesNode(NativeSegmentNode):
    page_size: int = 64

    def public_text(self) -> str:
        # This navigation container delegates searching to its original
        # message children rather than concatenating the same history twice.
        return ""

    def detail(self) -> str:
        return f"{self.label}\nExpand a message range to read each original public message."

    def children(self):
        return (*super().children(),
                *(NativeMessageRange(f"{self.key}/range/{start}", self.segment, self.read_source,
                                     start, min(start + self.page_size, len(self.segment.messages)))
                  for start in range(0, len(self.segment.messages), self.page_size)))


@dataclass(frozen=True)
class NativeMessageRange(ContextNode):
    segment: NativeMessages
    read_source: Callable[[Provenance], Awaitable[ContextSourceText]]
    start: int
    stop: int

    @property
    def label(self) -> str:
        return f"Messages {self.start + 1}–{self.stop}"

    def children(self):
        return tuple(NativeMessageNode(f"{self.key}/message/{i}", segment=self.segment,
                                      read_source=self.read_source,
                                      message=PiMessage.from_wire(self.segment.messages[i]), position=i)
                     for i in range(self.start, self.stop))

    def detail(self) -> str:
        return "Current native message range; expand to read the original public text."
