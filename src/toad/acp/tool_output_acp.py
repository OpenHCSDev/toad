"""ACP SDK tool-call content decoder, discovered lazily when live ACP payloads arrive."""

from __future__ import annotations

from acp import schema
from metaclass_registry.mro_dispatch import handles

from toad.tool_output import (
    ExternalToolContentDecoder,
    FileDiffToolOutputPart,
    TerminalToolOutputPart,
    TextSource,
    ToolContentDecoder,
    ToolOutputPart,
)


class AcpToolContentDecoder(ToolContentDecoder):
    """Decodes ACP SDK content blocks using the shared `ToolContentDecoder` handlers."""

    @handles(schema.ContentToolCallContent)
    def content(self, item):
        self.dispatch_sync(item.content)

    @handles(schema.TextContentBlock)
    def acp_text(self, item):
        self.text(item)

    @handles(schema.EmbeddedResourceContentBlock)
    def resource(self, item):
        self.dispatch_sync(item.resource)

    @handles(schema.TextResourceContents)
    def acp_text_resource(self, item):
        self.text_resource(item)

    @handles(schema.FileEditToolCallContent)
    def diff(self, item):
        self.part = FileDiffToolOutputPart(item.path, item.old_text, item.new_text)

    @handles(schema.TerminalToolCallContent)
    def terminal(self, item):
        self.part = TerminalToolOutputPart(item.terminal_id)


class AcpExternalToolContentDecoder(ExternalToolContentDecoder):
    """Registered decoder member discovered by `ExternalToolContentDecoder` on first ACP part."""

    @classmethod
    def decode(cls, item: object, source: TextSource) -> ToolOutputPart | None:
        decoder = AcpToolContentDecoder(source)
        decoder.dispatch_sync(item)
        return decoder.part
