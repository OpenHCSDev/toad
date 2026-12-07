"""Read-only context references. The SDK owns selection and token estimates."""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass, field, replace
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Awaitable, Callable

from agent_comms.context_store import (
    LATEST_CONTEXT, CapturedContext, ContextManifestCursor, ContextManifestPage,
)
from agent_comms.context_segments.native_messages import NativeMessages
from agent_comms.coordination.work import CoordinationWork
from agent_comms.coordination.errors import Refused
from agent_comms.coordination.working_memory_annotations import WorkingMemoryAnnotations
from agent_comms.execution.session_revision import SessionObservation
from agent_comms.cli_bridges.codex_provenance import CodexRolloutProvenance
from agent_comms.execution.turn_context import (
    ContextManifest,
    ContextSegment,
    ContextSourceText,
    Provenance,
    SegmentManifest,
    TurnContext,
)
from agent_comms.nominal.declared_family import DeclaredFamily
from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.pi_payloads import (
    NativeContextData,
    PiContent,
    PiMessage,
    TextContent,
    ThinkingContent,
    ToolCallContent,
)
from agent_comms.presentation import ReadState
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.registry_document import RegistryEntry
from agent_comms.registry.thread_status import (
    ActiveThreadPresence,
    HeartbeatThreadStatus,
    ThreadStatus,
)
from agent_comms.registry.threads import ExternalThread, Thread
from agent_comms.transport.runtime_request import RuntimeRequest
from agent_comms.transport.runtime_requests import (
    ContextAnnotationCorrectionRuntimeRequest,
    ContextCoreRuntimeRequest,
    ContextCoreSourceRuntimeRequest,
    ContextRecordedSegmentRuntimeRequest,
    ContextReferenceRuntimeRequest,
    ContextRuntimeRequest,
    ContextSourceRuntimeRequest,
)
from agent_comms.working_memory.working_memory_labels import ModelLabel
from agent_comms.working_memory.working_memory_questions import SpanAnswer
from metaclass_registry.mro_dispatch import handles

from toad.client.connection import Observing
from toad.client.structured_context import (
    AnswerPart,
    StructuredPart,
    ThinkingPart,
    ToolCallPart,
    compact_preview,
    format_structured_detail,
    parse_context_sections,
)
from toad.core.projection import MroProjection
from toad.thread_identity import ThreadIdentity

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
class ManifestNode(SegmentNode):
    segment: SegmentManifest
    read_source: Callable[[Provenance], Awaitable[ContextSourceText]]

    def children(self):
        return (
            *(ManifestNode(f"{self.key}/contributor/{i}", child, self.read_source)
              for i, child in enumerate(self.segment.contributors)),
            *(ReferenceNode(f"{self.key}/source/{i}", source, self.read_source)
              for i, source in enumerate(self.segment.provenance)),
        )

    def detail(self) -> str:
        return (f"{self.segment.kind.public_title()}\nEstimate: {self.segment.tokens:,} tokens\n"
                f"Original bytes: {self.segment.utf8_bytes:,}\n"
                f"Digest: {self.segment.sha256}\n\n"
                "This manifest records the request's sources and measurements, not its text. "
                "Current native base is not evidence of this earlier request's wording.")


@dataclass(frozen=True)
class RecordedTurnNode(SelfSearchedNode):
    manifest: ContextManifest
    inspection: ContextInspection

    @property
    def label(self) -> str:
        turn = self.manifest.turn.require_recorded()
        return f"Request {turn.occurrence.generation} · {turn.identity:.12}"

    def children(self):
        return tuple(RecordedSegmentNode(f"{self.key}/{i}", self.manifest,
                                         self.inspection, i)
                     for i in range(len(self.manifest.segments)))

    def detail(self) -> str:
        return (f"Recorded turn · {self.manifest.turn.require_recorded().identity}\n"
                f"Counter: {self.manifest.counter}\n\n"
                "Historical request observation, not an additional active context section. "
                "Segment counts are estimates, not provider measurements.")

    async def find(self, query: str, *, limit: int=100):
        count = 0
        for child in self.children():
            async for match in child.find(query, limit=limit - count):
                yield match
                count += 1
                if count == limit:
                    return


@dataclass(frozen=True)
class RecordedSegmentNode(SegmentNode, RecordedTurnNode):
    """An original request and navigation coordinate borrow its authenticated reader."""
    position: int
    contributors: tuple[int, ...] = ()

    @property
    def segment(self):
        return self.manifest.selected_segment(self.position, self.contributors)

    def children(self):
        segment = self.segment
        return (
            *(RecordedSegmentNode(f"{self.key}/contributor/{i}", self.manifest,
                                  self.inspection, self.position, (*self.contributors, i))
              for i in range(len(segment.contributors))),
            *(ReferenceNode(f"{self.key}/source/{i}", source,
                            partial(self.inspection.recorded_source,
                                    self.manifest, self.position))
              for i, source in enumerate(segment.provenance)),
        )

    async def source_text(self):
        return await self.inspection.recorded_segment(
            self.manifest, self.position, self.contributors)

    async def read(self) -> str:
        original = await self.source_text()
        return f"{original.description}\n\n{format_structured_detail(original.text)}"

    async def find(self, query: str, *, limit: int=100):
        # One complete selected value includes its annotation children. Search
        # that value once; opening a child still uses that exact child's path.
        original = await self.source_text()
        if query in original.text.casefold() or query in original.description.casefold():
            yield self

    def search_description(self) -> str:
        return f"{super().search_description()} · {self.manifest.turn.require_recorded().identity:.12}"

    def original_segments(self):
        yield self
        for index in range(len(self.segment.contributors)):
            child = RecordedSegmentNode(f"{self.key}/contributor/{index}", self.manifest,
                self.inspection, self.position, (*self.contributors, index))
            yield from child.original_segments()


@dataclass(frozen=True)
class AnnotationNode(SelfSearchedNode):
    """An original stored answer borrows the same authenticated span reader."""
    annotation: ModelLabel
    source: RecordedSegmentNode

    @property
    def label(self) -> str:
        original = self.annotation
        return (f"{original.question.question.public_title()} · {original.answer.public_title()} · "
                f"{original.public_description()}")

    def children(self):
        # Multiple answers can borrow the same recorded source. Their mounted
        # child positions are distinct; each navigation projection borrows the
        # original manifest/contributor reader, never a new proof or store.
        return (replace(self.source, key=f"{self.key}/source"),)

    async def read(self):
        original = await self.source.source_text()
        return self.describe_original(original)

    def describe_original(self, original: ContextSourceText) -> str:
        text = self.annotation.span.coordinates.public_text(original.text)
        provenance = "\n".join(source.public_description()
            for source in self.annotation.span.coordinates.provenance)
        return (f"{self.label}\n{original.description}\n"
                f"Question version: {self.annotation.question.sha256}\n"
                f"Span: {self.annotation.span.coordinates.offset}+"
                f"{self.annotation.span.coordinates.length} UTF8 bytes\n"
                f"Sources:\n{provenance}\n\n{text}")

    async def find(self, query: str, *, limit: int=100):
        if query in (await self.read()).casefold():
            yield self

    def correction_answers(self):
        family = self.annotation.question.question.answer_family
        return family.members_with(family)

    async def correct(self, answer: type[SpanAnswer], worktree: Path):
        return await self.source.inspection.correct_annotation(
            self.source, self.annotation, answer, worktree)


@dataclass(frozen=True)
class AnnotationSourceNode(SelfSearchedNode):
    """Navigation groups borrow original source facts, never infer authorship."""
    kind: type[ContextSegment]
    provenance: tuple[Provenance, ...]
    answers: tuple[AnnotationNode, ...]

    @property
    def label(self):
        return self.kind.public_title() + " · " + "; ".join(
            source.public_description() for source in self.provenance)

    def children(self):
        return self.answers

    def reader_path(self, key: str):
        # Label refinement can move an original answer between sections. Its
        # request/span key stays owned by the answer, not the grouping label.
        for answer in self.answers:
            path = answer.reader_path(key)
            if path:
                return (self, *path)
        return super().reader_path(key)

    def detail(self):
        return (self.label + "\n\nOriginal source descriptions group these answers. "
                "File paths or model probabilities do not establish an instruction's author.")

    async def find(self, query: str, *, limit: int=100):
        # One search borrows each authenticated selected value once. These
        # buffers leave with the operation; no corpus or text index is kept.
        acquired = {}
        count = 0
        for answer in self.answers:
            source = answer.source
            if source.key not in acquired:
                acquired[source.key] = await source.source_text()
            if query in answer.describe_original(acquired[source.key]).casefold():
                yield answer
                count += 1
                if count == limit:
                    return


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
class NativeSegmentNode(SegmentNode):
    segment: ContextSegment
    read_source: Callable[[Provenance], Awaitable[ContextSourceText]]

    def children(self):
        structured = tuple(
            StructuredSectionNode(f"{self.key}/section/{i}", part)
            for i, part in enumerate(parse_context_sections(self.public_text()))
        )
        return (
            *structured,
            *(ManifestNode(f"{self.key}/contributor/{i}", child, self.read_source)
              for i, child in enumerate(self.segment.contributor_manifests())),
            *(ReferenceNode(f"{self.key}/source/{i}", source, self.read_source)
              for i, source in enumerate(self.segment.provenance)),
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


class CoreInspection(ABC):
    """Availability of the backend's original Core contributor observation."""

    def roots(self, inspection: ContextInspection):
        return ()

    def groups(self, inspection: ContextInspection) -> tuple[tuple[str, tuple[ContextNode, ...], bool], ...]:
        return ()

    @property
    @abstractmethod
    def status(self) -> str:
        """Describe only this independently acquired contributor resource."""


@dataclass(frozen=True)
class UnavailableCoreInspection(CoreInspection):
    error: str = "Core contributors have not been acquired"

    @property
    def status(self) -> str:
        return f"Core instructions unavailable: {self.error}"


@dataclass(frozen=True)
class AcquiredCoreInspection(CoreInspection):
    context: TurnContext

    def roots(self, inspection: ContextInspection):
        return inspection.contributors(self.context)

    def groups(self, inspection: ContextInspection):
        return (("Current Core instructions · before next input", self.roots(inspection), True),)

    @property
    def status(self) -> str:
        return "Current Core instructions available"


@dataclass(frozen=True)
class ContextInspection:
    """Original observed objects and selection identity, shared by any frontend."""
    entry: RegistryEntry
    page: ContextManifestPage
    source: SessionObservation
    observed: Observing
    annotations: tuple[ModelLabel, ...] = ()
    imported_sources: tuple[CodexRolloutProvenance, ...] = ()
    core: CoreInspection = field(default_factory=UnavailableCoreInspection)

    @property
    def owner(self):
        return self.entry.thread

    @staticmethod
    def read(
        observed: Observing,
        owner: str,
        *,
        cursor: ContextManifestCursor = LATEST_CONTEXT,
        previous: tuple[CapturedContext, ...] = (),
    ):
        read = observed.context_inspection(owner, cursor=cursor, previous=previous)
        inspection_type = ThreadInspectionSource().project_value(read.entry.thread)(read.entry.status)
        return inspection_type(read.entry, read.page, read.source, observed, read.annotations, read.imported)

    async def acquire(self, revision: ReadState):
        return HoldingInspection(await self.acquire_core(), revision)

    def same_native_source(self, other: ContextInspection):
        """Whether a context read from the running agent for one still describes the other."""
        return (self.source == other.source and self.owner.same_launch(other.owner)
                and self.entry.status == other.entry.status)

    def recorded(self):
        # Later observations of the same original turn supersede only its view.
        turns = {resource.value.turn.require_recorded().identity: resource.value
                 for resource in self.page.resources}
        return tuple(RecordedTurnNode(f"turn/{identity}", manifest, self)
                     for identity, manifest in reversed(turns.items()))

    def changed_since(self, previous: ContextInspection) -> bool:
        """Whether the original recorded request observations changed."""
        return (self.page, self.annotations, self.imported_sources, self.core) != (
            previous.page, previous.annotations, previous.imported_sources, previous.core)

    def imported(self):
        return tuple(ReferenceNode(
            f"imported/{source.sha256}/{source.offset}/{source.instruction}", source,
            self.imported_source) for source in self.imported_sources)

    async def imported_source(self, source: Provenance):
        return await CoordinationWork.run_worker(partial(self.observed.imported_source, self.owner, source))

    def working_memory(self):
        if not self.annotations:
            return ()
        sections = {}
        for request in self.recorded():
            for root in request.children():
                for source in root.original_segments():
                    for annotation in self.annotations:
                        if source.segment.contains_span(annotation.span):
                            key = json.dumps(FieldCodec.encode(WorkingMemoryAnnotations.address(
                                annotation.span, annotation.question, annotation.classifier)),
                                sort_keys=True, separators=(",", ":"))
                            sections.setdefault(annotation.working_memory_section, {}).setdefault(
                                key, AnnotationNode(
                                    f"{source.key}/annotation/{key}",
                                    annotation, source))
        groups = []
        for section, nodes in sections.items():
            sources = {}
            for node in nodes.values():
                coordinates = node.annotation.span.coordinates
                sources.setdefault((coordinates.kind, coordinates.provenance), []).append(node)
            groups.append((section, tuple(
                AnnotationSourceNode(f"working-memory/{section}/{answers[0].key}",
                    kind, provenance, tuple(answers))
                for (kind, provenance), answers in sources.items()), False))
        return tuple(groups)

    async def find(self, roots: tuple[ContextNode, ...], query: str, *, limit: int=100):
        """Bound result widgets while reading the selected original public sources."""
        normalized = query.casefold()
        matches = []
        for node in roots:
            async for match in node.find(normalized, limit=limit - len(matches)):
                matches.append(match)
                if len(matches) == limit:
                    return tuple(matches)
        return tuple(matches)

    async def _request(self, request: RuntimeRequest):
        """Core's host asks this inspection's owner incarnation, which it checks is current."""
        return await CoordinationWork.run_worker(partial(self.observed.owner_request, self.owner.incarnation, request))

    async def native(self):
        payload = await self._request(ContextRuntimeRequest(thread=self.owner.name))
        context = await CoordinationWork.run_worker(partial(FieldCodec.decode, NativeContextData, payload))
        return context.require_session_file(self.owner.runtime.path)

    async def acquire_core(self):
        payload = await self._request(ContextCoreRuntimeRequest(thread=self.owner.name))
        context = await CoordinationWork.run_worker(partial(FieldCodec.decode, TurnContext, payload))
        if context.thread != self.owner.incarnation:
            raise ValueError("Core context belongs to another thread incarnation")
        return replace(self, core=AcquiredCoreInspection(context))

    async def core_source(self, context: TurnContext, position: int, source: Provenance):
        payload = await self._request(ContextCoreSourceRuntimeRequest(
            thread=self.owner.name, owner=context.thread, segment=position,
            manifest=context.segments[position].manifest(0), source=source))
        return await CoordinationWork.run_worker(partial(FieldCodec.decode, ContextSourceText, payload))

    async def current_source(self, context: NativeContextData, position: int, source: Provenance):
        payload = await self._request(ContextSourceRuntimeRequest(
            thread=self.owner.name, observation=context.observation(), segment=position, source=source))
        return FieldCodec.decode(ContextSourceText, payload)

    async def recorded_source(self, manifest: ContextManifest, position: int, source: Provenance):
        payload = await self._request(ContextReferenceRuntimeRequest(
            thread=self.owner.name, record=self.page.reference(manifest), turn=manifest.turn,
            request_id=manifest.request_id, segment=position, source=source))
        return FieldCodec.decode(ContextSourceText, payload)

    async def recorded_segment(self, manifest: ContextManifest, position: int, contributors: tuple[int, ...]=()):
        payload = await self._request(ContextRecordedSegmentRuntimeRequest(
            thread=self.owner.name, record=self.page.reference(manifest), turn=manifest.turn,
            request_id=manifest.request_id, segment=position, contributors=contributors))
        return FieldCodec.decode(ContextSourceText, payload)

    async def correct_annotation(self, source: RecordedSegmentNode, label: ModelLabel, answer: type[SpanAnswer], worktree: Path):
        payload = await self._request(ContextAnnotationCorrectionRuntimeRequest(
            thread=self.owner.name, record=self.page.reference(source.manifest), turn=source.manifest.turn,
            request_id=source.manifest.request_id, segment=source.position,
            contributors=source.contributors, label=label, answer=answer, worktree=Checkout(worktree)))
        return FieldCodec.decode(ModelLabel, payload)

    def active(self, context: NativeContextData):
        return tuple(SegmentNodes(f"native/{context.identity.session_id}/{i}/{segment.declared_name}/{segment.sha256}",
                                 partial(self.current_source, context, i)).project_value(segment)
                     for i, segment in enumerate(context.segments))

    def contributors(self, context: TurnContext):
        return tuple(SegmentNodes(f"core/{context.thread.name}/{context.thread.created_at}/{i}/{segment.declared_name}",
                     partial(self.core_source, context, i)).project_value(segment)
                     for i, segment in enumerate(context.segments))


class SavedContextInspection(ContextInspection):
    """A stopped thread borrows retained records, never an owner socket."""

    async def acquire(self, revision: ReadState):
        return SavedInspection(self, revision)

    async def recorded_source(self, manifest: ContextManifest, position: int, source: Provenance):
        return await CoordinationWork.run_worker(partial(
            self.observed.saved_source, self.owner.name, self.page.reference(manifest), position, source))

    async def recorded_segment(self, manifest: ContextManifest, position: int, contributors: tuple[int, ...]=()):
        segment = await CoordinationWork.run_worker(partial(
            self.observed.saved_segment, self.owner.name, self.page.reference(manifest), position, contributors))

        async def unavailable(original: SegmentManifest) -> str:
            return "Public SDK text was not retained in this saved record; no live preview is available."

        text = await segment.public_text(unavailable)
        return ContextSourceText(segment.public_description(), text)


class ThreadInspectionSource(MroProjection[Callable[[ThreadStatus], type[ContextInspection]]]):
    """A thread with no owner runtime reads its retained records; a native thread's status
    decides whether its owner can answer for a live core."""

    @handles(Thread)
    def native(self, thread: Thread) -> Callable[[ThreadStatus], type[ContextInspection]]:
        return ThreadStatusInspection().project_value

    @handles(ExternalThread)
    def external(self, thread: ExternalThread) -> Callable[[ThreadStatus], type[ContextInspection]]:
        """A claude.ai or CLI session: the connector is its pipe, never an owner to ask."""
        return lambda status: SavedContextInspection


class ThreadStatusInspection(MroProjection[type[ContextInspection]]):
    """A native thread's registry state selects the inspection's source capability."""

    @handles(ThreadStatus)
    def saved(self, status: ThreadStatus) -> type[ContextInspection]:
        return SavedContextInspection

    @handles(ActiveThreadPresence)
    def live(self, status: ActiveThreadPresence) -> type[ContextInspection]:
        return ContextInspection

    @handles(HeartbeatThreadStatus)
    def heartbeat(self, status: HeartbeatThreadStatus) -> type[ContextInspection]:
        """Seen only by heartbeat, with no owner process to answer for a live core."""
        return SavedContextInspection


class InspectionState(DeclaredFamily, affix="Inspection"):
    """One inspection lifetime; Textual owns workers and Tree resources separately."""

    def observed_at(self, revision: ReadState) -> bool:
        return True

    def observe(self, revision: ReadState) -> InspectionState:
        return self

    @property
    def manifest_sources(self):
        return ()

    async def acquire(
        self,
        observed: Observing,
        revision: ReadState,
        identity: ThreadIdentity,
        *,
        cursor: ContextManifestCursor = LATEST_CONTEXT,
    ) -> InspectionState:
        if not observed.observes(identity.root):
            raise ValueError("Selected context belongs to another wire root")
        inspection = await CoordinationWork.run_worker(partial(ContextInspection.read, observed,
            identity.thread_name(), cursor=cursor, previous=self.manifest_sources))
        return await inspection.acquire(revision)

    def receive_inspection(self, acquired: InspectionState) -> InspectionState:
        return acquired

    def inspection_differs(self, inspection: ContextInspection) -> bool:
        return True

    def needs_native(self, inspection: ContextInspection, force: bool) -> bool:
        return True

    def same_source(self, inspection: ContextInspection) -> bool:
        return False

    def present[Result](self, consumer: Callable[[HoldingInspection], Result]) -> None:
        """A detached or unacquired owner has no inspection to present."""

    def present_acquired[Result](
        self, previous: InspectionState, consumer: Callable[[HoldingInspection], Result]
    ) -> None:
        """Publish acquired answers through this inspection's resource state."""
        self.present(consumer)

    def with_native(self, inspection: ContextInspection, native: NativeContextData) -> InspectionState:
        return self

    def native_failed(self, inspection: ContextInspection, error: Exception) -> InspectionState:
        return self

    def prepare_native[Result](self, consumer: Callable[[HoldingInspection], Result]) -> None:
        """An owner without an inspection cannot accept native context work."""

    def presentation_current(self, captured: HoldingInspection) -> bool:
        return False

    def contains_native(self, matches: Callable[[NativeContextData], bool]) -> bool:
        """Ask the acquired native resource; unread states own no such resource."""
        return False

    @property
    def status(self) -> str:
        return "No managed thread context available"


class DetachedInspection(InspectionState):
    async def acquire(
        self,
        observed: Observing,
        revision: ReadState,
        identity: ThreadIdentity,
        *,
        cursor: ContextManifestCursor = LATEST_CONTEXT,
    ) -> InspectionState:
        return self


class ReadingOwnerInspection(InspectionState):
    def observed_at(self, revision: ReadState) -> bool:
        return False

    def observe(self, revision: ReadState) -> InspectionState:
        return ObservedOwnerInspection(revision)


class RevisionedInspection(InspectionState, declared_name=None):
    """An inspection pinned to a read revision."""

    revision: ReadState

    def observed_at(self, revision: ReadState) -> bool:
        return self.revision == revision


@dataclass(frozen=True)
class ObservedOwnerInspection(RevisionedInspection, ReadingOwnerInspection):
    revision: ReadState


@dataclass(frozen=True)
class HoldingInspection(RevisionedInspection):
    inspection: ContextInspection
    revision: ReadState

    @property
    def manifest_sources(self):
        return self.inspection.page.resources

    @property
    def thread_identity(self) -> ThreadIdentity:
        return ThreadIdentity(self.inspection.owner.incarnation, str(self.inspection.observed.root))

    def observe(self, revision: ReadState) -> InspectionState:
        return replace(self, revision=revision)

    def same_source(self, inspection: ContextInspection) -> bool:
        return inspection.same_native_source(self.inspection)

    def inspection_differs(self, inspection: ContextInspection) -> bool:
        return not self.same_source(inspection) or inspection.changed_since(self.inspection)

    def needs_native(self, inspection: ContextInspection, force: bool) -> bool:
        return force or self.inspection_differs(inspection)

    def present[Result](self, consumer: Callable[[HoldingInspection], Result]) -> None:
        consumer(self)

    def present_acquired[Result](
        self, previous: InspectionState, consumer: Callable[[HoldingInspection], Result]
    ) -> None:
        # A recorded-only acquisition is not the replacement for an already
        # painted native context. Keep that original tree while native reads
        # join; success or refusal publishes the actual replacement below.
        if not previous.contains_native(bool):
            self.present(consumer)

    def groups(self):
        return (*self.inspection.core.groups(self.inspection),
                *self.inspection.working_memory(),
                ("Imported instructions · historical, not current", self.inspection.imported(), False),
                ("Recorded requests · this page's source evidence", self.inspection.recorded(), False))

    def prepare_native[Result](self, consumer: Callable[[HoldingInspection], Result]) -> None:
        consumer(self)

    def with_native(self, inspection: ContextInspection, native: NativeContextData) -> InspectionState:
        return NativeInspection(self.inspection, self.revision, native) if self.same_source(inspection) else self

    def native_failed(self, inspection: ContextInspection, error: Exception) -> InspectionState:
        return UnavailableNativeInspection(self.inspection, self.revision, str(error)) if self.same_source(inspection) else self

    def current_roots(self):
        return self.inspection.core.roots(self.inspection)

    async def find(self, query: str, selected):
        roots = selected.search_roots if selected is not None else ContextNode.search_roots
        sources = await CoordinationWork.run_worker(partial(roots, self.current_roots))
        return await self.inspection.find(sources, query)

    def native_matches(self, current: InspectionState) -> bool:
        return not current.contains_native(bool)

    def presentation_current(self, captured: HoldingInspection) -> bool:
        """Prepared content survives observations, not source/resource changes."""
        return (self.thread_identity == captured.thread_identity
                and not self.inspection_differs(captured.inspection)
                and captured.native_matches(self))

    @property
    def status(self) -> str:
        thread_name = self.thread_identity.thread_name()
        return self._status_step(thread_name)

    def _status_step(self, thread_name) -> str:
        return f"{thread_name} · {self.inspection.core.status}\nReading native context…"


class SettledInspection(HoldingInspection, declared_name=None):
    """A holding inspection whose native phase is already settled, so acquisitions publish immediately."""

    def present_acquired[Result](
        self, previous: InspectionState, consumer: Callable[[HoldingInspection], Result]
    ) -> None:
        self.present(consumer)


class SavedInspection(SettledInspection):
    """Only saved context is available; there is no native read to schedule."""

    def prepare_native[Result](self, consumer: Callable[[HoldingInspection], Result]) -> None:
        pass

    def _status_step(self, thread_name) -> str:
        return (f"{thread_name} · stopped · saved context records\n"
                "Live Core/native preview unavailable; no owner process is required.")


@dataclass(frozen=True)
class NativeInspection(SettledInspection):
    native: NativeContextData

    def receive_inspection(self, acquired) -> InspectionState:
        if self.same_source(acquired.inspection):
            return NativeInspection(acquired.inspection, acquired.revision, self.native)
        return acquired

    def needs_native(self, inspection: ContextInspection, force: bool) -> bool:
        return force or not self.same_source(inspection)

    def with_native(self, inspection: ContextInspection, native: NativeContextData) -> InspectionState:
        if not self.same_source(inspection) or native == self.native:
            return self
        return NativeInspection(self.inspection, self.revision, native)

    def groups(self):
        return (
            ("Current native base · before next input and provider hooks", self.inspection.active(self.native), True),
            *super().groups(),
        )

    def current_roots(self):
        return (*super().current_roots(), *self.inspection.active(self.native))

    def contains_native(self, matches: Callable[[NativeContextData], bool]) -> bool:
        return matches(self.native)

    def native_matches(self, current: InspectionState):
        return current.contains_native(lambda native: native is self.native)

    def _status_step(self, thread_name) -> str:
        return (f"{thread_name} · {self.inspection.core.status}; native base available\n"
                f"Segment counts: estimates ({self.native.counter}) · provider totals unavailable")


@dataclass(frozen=True)
class UnavailableNativeInspection(SettledInspection):
    error: str

    def receive_inspection(self, acquired) -> InspectionState:
        if self.same_source(acquired.inspection):
            return UnavailableNativeInspection(acquired.inspection, acquired.revision, self.error)
        return acquired

    def needs_native(self, inspection: ContextInspection, force: bool) -> bool:
        return force or not self.same_source(inspection)

    def _status_step(self, thread_name) -> str:
        return f"{thread_name} · {self.inspection.core.status}\nNative detail unavailable: {self.error}"
