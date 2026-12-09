"""A message an agent sends from a tool call is a message: the page's source draws it as its
own wire row, with the header every message has, and the call's output only names it."""

from __future__ import annotations

from dataclasses import replace

from agent_comms.execution.acp_extension import TranscriptSnapshotUpdate
from agent_comms.execution.session_file import RegistrySessionLocation
from agent_comms.nominal.field_codec import ToolCallId
from agent_comms.transcript.transcript_events import (
    SentTranscript,
    ToolEndTranscript,
    ToolStartTranscript,
)
from support.journals import assistant_entry, write_journal

from toad.client.fragment_parts import Shown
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


def test_a_tool_call_names_the_message_it_sent_and_never_draws_its_body(workspace):
    events, _report, resolve_sent = sent_from_a_tool(workspace)

    (tool,) = fragments(events, resolve_sent)

    assert isinstance(tool, ToolTranscriptFragment)
    (named,) = [block.selection_text for part in tool.output_parts for block in part.line_blocks]
    assert named.startswith("Sent source") and "peer" in named
    assert all(BODY not in block.selection_text for block in tool.blocks(Shown(details_open=True)))


def test_a_page_draws_a_tool_sent_message_once_as_its_wire_row(workspace):
    events, report, resolve_sent = sent_from_a_tool(workspace)

    drawn = fragments((*events, report), resolve_sent)

    (message,) = [fragment for fragment in drawn if isinstance(fragment, SentMessageFragment)]
    assert BODY in message.body_text and message.message_header[0].label.startswith("source")


def test_the_threads_source_draws_what_it_sent_as_its_own_row(workspace):
    """The page source, not the tool slot, owns the message: a thread's page carries every
    message the thread sent as a wire row, whichever page the tool call lands on."""
    _events, report, _resolve = sent_from_a_tool(workspace)
    page = TranscriptSnapshotUpdate.capture(workspace.comms.transcripts, "source").page

    assert [event.source for event in page.events if isinstance(event, SentTranscript)] == [report.source]
