"""A remote page carries publication answers, never filesystem work for the renderer."""

from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.transcript.transcript_wire import TranscriptPage

from toad.client.transcript_render import TranscriptPageRenderTask
from toad.widgets.transcript_fragments import TEXTUAL_FRAGMENT_CLASSES
from toad.client.message_file_links import NO_PAGE_FILES


def test_remote_page_renders_without_the_server_bus(workspace):
    workspace.thread("source")
    workspace.thread("peer")
    message = workspace.comms.messaging.send("source", "peer", "PHONE_REMOTE_PUBLICATION").message
    page = workspace.comms.transcripts.capture_page_read("source").read()
    remote = FieldCodec.decode(TranscriptPage, FieldCodec.encode(page))
    database = workspace.comms.bus.bus.path
    absent = database.with_suffix(".off-device")
    database.rename(absent)
    try:
        prepared = TranscriptPageRenderTask(remote, TEXTUAL_FRAGMENT_CLASSES, NO_PAGE_FILES).execute()
    finally:
        absent.rename(database)
    assert len(prepared.outgoing_coverage) == 1
    reference, = prepared.outgoing_coverage
    assert reference.message == message.reference
    assert reference.scope.root == str(workspace.comms.root)
    assert reference.scope.recipient == workspace.comms.registry.require("source").incarnation
