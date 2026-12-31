"""What a native message shows."""

import json

from agent_comms.execution.pi_payloads import AssistantMessage, ReportedParts
from agent_comms.execution.provider_records import TextContent, ToolCallContent
from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.nominal.field_codec import ToolCallId
from toad.core.context_nodes import NativeMessageNode


def test_native_message_text_includes_its_tool_calls():
    call = ToolCallContent(id=ToolCallId("call-1"), name="read", arguments={"path": "notes.md"})
    message = AssistantMessage(content=ReportedParts((TextContent(text="Reading the notes."), call)))
    node = NativeMessageNode("native/0", None, None, message, 0)

    said, called = node.public_text().split("\n", 1)
    assert said == "Reading the notes."
    shown = json.loads(called)
    assert shown == FieldCodec.encode(call)
    assert (shown["name"], shown["arguments"]) == ("read", {"path": "notes.md"})
