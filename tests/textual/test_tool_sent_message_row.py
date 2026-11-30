"""A message an agent sends from a tool call is a message: history draws it as its own row,
with the header every message has, and the call's output only names it. A page that already
draws the message as a bus row draws it once."""

from __future__ import annotations

from dataclasses import replace

from agent_comms.acp_extension import TranscriptSnapshotUpdate
from agent_comms.execution.session_file import RegistrySessionLocation
from agent_comms.nominal.field_codec import ToolCallId
from agent_comms.transcript.transcript_events import (
    SentTranscript,
    ToolEndTranscript,
    ToolStartTranscript,
)
from support.journals import assistant_entry, write_journal

from toad.client.fragments import Shown
from toad.client.message_file_links import NO_PAGE_FILES
from toad.client.transcript_fragments import (
    FragmentPlan,
    SentMessageFragment,
    ToolTranscriptFragment,
)
from toad.widgets.transcript_fragments import TEXTUAL_FRAGMENT_CLASSES

BODY = "A_MESSAGE_SENT_FROM_A_TOOL"


def sent_from_a_tool(workspace):
    source = workspace.thread("source")
    workspace.thread("peer")
    journal = write_journal(workspace.project / "source.jsonl", assistant_entry("PREFIX", id="prefix"))
    workspace.comms.registry.declare(
        replace(source, session_file=RegistrySessionLocation.from_path(str(journal), workspace.comms.root)))
    record = workspace.comms.messaging.send("source", "peer", BODY).message
    report = SentTranscript.from_message(record)
    call = ToolCallId("send-call")
    events = (
        ToolStartTranscript(tool_call_id=call, tool_name="comms_send", position=1, timestamp=1.0),
        ToolEndTranscript(tool_call_id=call, tool_name="comms_send", position=2, timestamp=2.0,
                          sent_message=report),
    )
    snapshot = TranscriptSnapshotUpdate.capture(workspace.comms.transcripts, "source")
    return events, report, snapshot.identity.wire_frontier.resolve_sent_messages


def fragments(events, resolve_sent):
    return FragmentPlan.read(events, resolve_sent=resolve_sent, classes=TEXTUAL_FRAGMENT_CLASSES,
                             files=NO_PAGE_FILES,
                             owner="owner").fragments()


def test_a_tool_sent_message_is_its_own_row_and_the_call_only_names_it(workspace):
    events, _report, resolve_sent = sent_from_a_tool(workspace)

    tool, message = fragments(events, resolve_sent)

    assert isinstance(tool, ToolTranscriptFragment) and isinstance(message, SentMessageFragment)
    assert tool.source_identity != message.source_identity, "toggling one never folds the other"
    assert message.message_header[0].label.startswith("source")
    assert BODY in message.body_text
    output = [block.selection_text for part in tool.output_parts for block in part.line_blocks]
    assert output == [f"Sent {message.row.route_text}"], "the call names the message, not its body"
    assert all(BODY not in block.selection_text for block in tool.blocks(Shown(details_open=True)))


def test_a_page_that_draws_the_message_as_a_bus_row_draws_it_once(workspace):
    events, report, resolve_sent = sent_from_a_tool(workspace)

    drawn = fragments((*events, report), resolve_sent)

    assert sum(isinstance(fragment, SentMessageFragment) for fragment in drawn) == 1
