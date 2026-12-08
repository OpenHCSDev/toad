"""Decoded tool output owns its presentation and preparation lifetime.

ACP dictionaries end at ``decode_content``. Presentation cases and the mounted
output owner operate on captured values, including when an adapter mutates an
earlier dictionary or changes Read's filename without changing its text.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass
from difflib import unified_diff
from functools import cached_property, partial
from pathlib import PurePath

from agent_comms.execution.tool_results import SENT_MESSAGE_MIME, ToolDiff, ToolText
from agent_comms.execution.transcript_sources import AssignedTranscriptSource
from agent_comms.messaging.sent_message import PublishedSentMessage
from agent_comms.nominal.declared_family import DeclaredFamily
from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.transcript.transcript_events import SentTranscript, ToolEndTranscript
from metaclass_registry.mro_dispatch import MroDispatch, handles
from rich.text import Text

from toad.client.line_blocks import (
    Body,
    CodeBody,
    LineBlock,
    MarkdownBody,
    MutedRole,
    ToolOutputRole,
)
from toad.message_rows import MessageRow
from toad.patch import parse_numbered_patch, parse_patch
from toad.rich_preparation import RichTextBody


class ToolDetails(ABC):
    """A tool output part's only rendered details contract."""

    @property
    @abstractmethod
    def line_blocks(self) -> tuple[LineBlock, ...]: ...


class ToolOutputPart(ToolDetails, DeclaredFamily, affix="ToolOutputPart"):
    """A captured output value; each case owns its semantic detail blocks."""

    @property
    def has_details(self) -> bool:
        return True

    def permission_preview(self) -> ToolOutputPart | None:
        """Permission previews accept only text and file diffs."""
        return None

    @property
    def sent_reports(self) -> tuple[SentTranscript, ...]:
        return ()

    @property
    def standalone_messages(self) -> tuple[PublishedSentMessageToolOutputPart, ...]:
        return ()

    def project_messages(self, resolved) -> ToolOutputPart:
        return self

    @property
    def preview_dimensions(self) -> tuple[int, int] | None:
        return None


@dataclass(frozen=True)
class TextToolOutputPart(ToolOutputPart):
    text: str

    def permission_preview(self) -> ToolOutputPart:
        # Permission questions interpret all text as Markdown, independent of
        # the streaming output's Read/ANSI/literal heuristics.
        return MarkdownToolOutputPart(self.text)


class ShapedTextToolOutputPart(TextToolOutputPart):
    """Text no file is named for: its own shape picks its presentation."""

    @classmethod
    @abstractmethod
    def accepts(cls, text: str) -> bool: ...

    @classmethod
    def from_text(cls, text: str) -> ShapedTextToolOutputPart:
        # Text presentation is not prescribed by ACP. The member owns its
        # heuristic, and new cases never add a second consumer inventory.
        candidates = [member for member in cls.members_with(SpecificTextToolOutputPart)
                      if member.accepts(text)] or [
                          member for member in cls.members_with(LiteralTextToolOutputPart)
                          if member.accepts(text)
                      ]
        if len(candidates) != 1:
            raise ValueError("Tool text requires exactly one presentation owner")
        return candidates[0](text)


class SpecificTextToolOutputPart(ShapedTextToolOutputPart):
    """An ANSI/Markdown interpretation takes precedence."""


class LiteralTextToolOutputPart(ShapedTextToolOutputPart):
    """The remaining text is literal; member order is never priority."""


class PlainTextToolOutputPart(LiteralTextToolOutputPart):
    @classmethod
    def accepts(cls, text: str) -> bool:
        return True

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return (Body(self.text, role=ToolOutputRole, bar=MutedRole),)


class AnsiTextToolOutputPart(SpecificTextToolOutputPart):
    @classmethod
    def accepts(cls, text: str) -> bool:
        return "\x1b" in text

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return (RichTextBody(Text.from_ansi(self.text)),)


class MarkdownToolOutputPart(SpecificTextToolOutputPart):
    @classmethod
    def accepts(cls, text: str) -> bool:
        return "\x1b" not in text and (
            "```" in text or re.search(r"^#{1,6}\s.*$", text, re.MULTILINE) is not None
        )

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return (MarkdownBody(self.text, role=ToolOutputRole, bar=MutedRole),)


@dataclass(frozen=True)
class ReadToolOutputPart(TextToolOutputPart):
    """A file's contents as the Read tool returned them, highlighted as its suffix's language."""

    path: str

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return (CodeBody(self.text, bar=MutedRole, language=PurePath(self.path).suffix.removeprefix(".")),)


class TextSource(ABC):
    """What a tool call says its text is, decoded once from its ACP input."""

    @abstractmethod
    def text_part(self, text: str) -> TextToolOutputPart: ...


class NoReadFile(TextSource):
    """No Read call names a file for the text."""

    def text_part(self, text: str) -> TextToolOutputPart:
        return ShapedTextToolOutputPart.from_text(text)


@dataclass(frozen=True)
class ReadFile(TextSource):
    """The text is the contents of the file a Read call names."""

    path: str

    def text_part(self, text: str) -> TextToolOutputPart:
        return ReadToolOutputPart(text, self.path)


@dataclass(frozen=True)
class PatchToolOutputPart(ToolOutputPart):
    source: str

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return (parse_patch(self.source),)

    @property
    def preview_dimensions(self) -> tuple[int, int]:
        return len(self.source), self.source.count("\n")


@dataclass(frozen=True)
class NumberedPatchToolOutputPart(ToolOutputPart):
    """Pi's retained numbered edits already contain their reported line numbers."""

    source: str

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return (parse_numbered_patch(self.source),)


class LiteralToolOutputPart(ToolOutputPart, declared_name=None):
    """A tool output part whose line blocks are prepared from its literal text."""

    literal: str

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return PlainTextToolOutputPart(self.literal).line_blocks


@dataclass(frozen=True)
class SentMessageToolOutputPart(LiteralToolOutputPart):
    """A report without source proof retains its full, non-interactive evidence."""

    message: SentTranscript
    literal: str

    @classmethod
    def capture(cls, message, literal=None):
        if literal is None:
            import json

            from agent_comms.nominal.field_codec import FieldCodec

            literal = json.dumps(FieldCodec.encode(message))
        return cls(message, literal)

    @property
    def sent_reports(self):
        return (self.message,)

    def project_messages(self, resolved):
        decoder = ToolContentDecoder(report=self)
        decoder.dispatch_sync(resolved[self.message])
        return decoder.part


@dataclass(frozen=True)
class PublishedSentMessageToolOutputPart(LiteralToolOutputPart):
    """A proved publication: the message is drawn as its own row, so the call's output only
    names it, with its route and time, and never draws its body a second time."""

    message: PublishedSentMessage
    literal: str
    row: MessageRow

    @property
    def standalone_messages(self):
        return (self,)

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return (Body(f"Sent {self.row.route_text}", role=ToolOutputRole, bar=MutedRole),)


@dataclass(frozen=True)
class FileDiffToolOutputPart(ToolOutputPart):
    path: str
    old_text: str | None
    new_text: str

    def permission_preview(self) -> ToolOutputPart:
        return self

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        lines = unified_diff((self.old_text or "").splitlines(), self.new_text.splitlines(),
                             self.path, self.path, lineterm="")
        source = "\n".join(lines)
        return (parse_patch(source),) if source else ()


class OmittedToolOutputPart(ToolOutputPart):
    """Content with no details in this view, including externally owned terminals."""

    @property
    def has_details(self) -> bool:
        return False

    @cached_property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return ()


@dataclass(frozen=True)
class UnrenderedToolOutputPart(OmittedToolOutputPart):
    """ACP media without a text projection has no rendered details."""

    source: object


@dataclass(frozen=True)
class TerminalToolOutputPart(OmittedToolOutputPart):
    """ACP terminal output is projected by its existing terminal owner."""

    terminal_id: str

class ExternalToolContentDecoder(
    DeclaredFamily,
    affix="ExternalToolContentDecoder",
    discovery_package="toad.acp.tool_output_acp",
):
    """External SDK tool-content decoders discovered only when a non-Comms part arrives."""

    @classmethod
    def decode_all(cls, item: object, source: TextSource) -> ToolOutputPart | None:
        for member in cls.members_with(cls):
            part = member.decode(item, source)
            if part is not None:
                return part
        return None

    @classmethod
    @abstractmethod
    def decode(cls, item: object, source: TextSource) -> ToolOutputPart | None: ...


class ToolContentDecoder(MroDispatch):
    def __init__(self, source: TextSource = NoReadFile(), *, report=None):
        self.source = source
        self.report = report
        self.part = None

    @handles(ToolText)
    def text(self, item):
        self.part = self.source.text_part(item.text)

    @handles(ToolDiff)
    def text_resource(self, item):
        if item.mime_type == SENT_MESSAGE_MIME:
            try:
                message = FieldCodec.decode(SentTranscript, json.loads(item.text))
            except (TypeError, ValueError):
                # Unsupported or malformed external evidence stays complete.
                self.part = PlainTextToolOutputPart(item.text)
            else:
                self.part = SentMessageToolOutputPart.capture(message, item.text)
        elif item.mime_type == 'application/vnd.agent-comms.numbered-diff':
            self.part = NumberedPatchToolOutputPart(item.text)
        else:
            self.part = PatchToolOutputPart(item.text) if item.mime_type == 'text/x-diff' else UnrenderedToolOutputPart(item)

    @handles(SentTranscript)
    def sent_report(self, message):
        self.part = self.report or SentMessageToolOutputPart.capture(message)

    @handles(PublishedSentMessage)
    def published_message(self, message):
        assert self.report is not None
        original = message.original
        self.part = PublishedSentMessageToolOutputPart(
            message, self.report.literal, MessageRow(original, message.scope.recipient.name))

    def decode(self, item: object) -> ToolOutputPart:
        self.dispatch_sync(item)
        if self.part is not None:
            return self.part
        external = ExternalToolContentDecoder.decode_all(item, self.source)
        return external if external is not None else UnrenderedToolOutputPart(item)


def decode_content(item: object, source: TextSource = NoReadFile()) -> ToolOutputPart:
    return ToolContentDecoder(source).decode(item)


class ToolOutput:
    """Decoded parts shared by the live and saved line-block renderers."""

    def __init__(self) -> None:
        self.parts: tuple[ToolOutputPart, ...] = ()
        self.suppress_auto_expansion = False

    @staticmethod
    def capture_parts(tool_call: object, *, content=None) -> tuple[ToolOutputPart, ...]:
        """Pure ACP interpretation, shared by live ingress and saved workers."""
        raw_input = tool_call.raw_input
        path = (
            raw_input.get("path") or raw_input.get("file_path") or raw_input.get("filePath")
            if isinstance(raw_input, dict) else None
        )
        source = ReadFile(path) if tool_call.kind == "read" and isinstance(path, str) else NoReadFile()
        contents = (tool_call.content or ()) if content is None else content
        return tuple(decode_content(item, source) for item in contents)

    @staticmethod
    def project_sent(parts, scope):
        reports = tuple(message for part in parts for message in part.sent_reports)
        if scope is None or not reports:
            return parts
        return ToolOutput.apply_sent(parts, AssignedTranscriptSource.open(scope).resolve_sent_messages(reports))

    @staticmethod
    def apply_sent(parts, resolved):
        return tuple(part.project_messages(resolved) for part in parts)

    @classmethod
    def capture_recorded(cls, status, events):
        end = next((event for event in reversed(events) if isinstance(event, ToolEndTranscript)), None)
        return cls.capture_parts(status.call, content=end.result_parts if end is not None else ())

    @classmethod
    def capture_projection(cls, status, scope):
        return status.project_scope_output(cls.capture_parts(status.call), cls, scope)

    def replace(
        self, tool_call: object, *, parts: tuple[ToolOutputPart, ...] | None = None,
    ) -> None:
        self.suppress_auto_expansion = tool_call.kind == "read"
        self.parts = self.capture_parts(tool_call) if parts is None else parts

    @property
    def line_blocks(self) -> tuple[LineBlock, ...]:
        return tuple(block for part in self.parts for block in part.line_blocks)

    @property
    def has_content(self) -> bool:
        return any(part.has_details for part in self.parts)

    def preview_fits(self) -> bool:
        dimensions = [
            size for part in self.parts if (size := part.preview_dimensions) is not None
        ]
        return (
            bool(dimensions)
            and sum(size[0] for size in dimensions) <= 16000
            and sum(size[1] for size in dimensions) <= 200
        )
