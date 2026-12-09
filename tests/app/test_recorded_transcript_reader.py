"""A recorded transcript keeps its selected source through snapshot, refresh and presentation, with no live owner."""

import json
from dataclasses import replace

import pytest
from agent_comms.execution.acp_extension import (
    TranscriptSnapshotUpdate,
    decode_updates,
)
from agent_comms.execution.session_updates import encode_updates
from agent_comms.coordination.errors import HistoricalSourceChanged, ReloadRequired
from agent_comms.execution.session_file import RegistrySessionLocation
from agent_comms.execution.transcript_sources import (
    EarlierThan,
    LaterThan,
)
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_identity import ThreadIncarnationRecord
from agent_comms.registry.threads import NativeThread
from agent_comms.transcript.transcript_wire import (
    RecordedPageSource,
    RecordedTranscriptReadIdentity,
)
from agent_comms.transport.tools.reads import TranscriptPageRead
from agent_comms.ui_model.observation import NotPublished
from support.coordination import coordination_fact
from support.journals import assistant_entry, write_journal
from support.roots import installed_wire

from toad.transcript_scope import KnownTranscript


@pytest.fixture
def recorded(tmp_path, workspace):

    old, live = installed_wire(tmp_path / "old"), workspace.comms
    native = write_journal(tmp_path / "authored.jsonl", assistant_entry("recorded answer", id="answer-1"))
    old.registry.declare(NativeThread("reader", frozenset(), Checkout(old.root),
                                created_at=10.0, session_file=RegistrySessionLocation.from_path(str(native), old.root)))
    live.registry.declare(NativeThread("reader", frozenset(), Checkout(live.root), created_at=20.0))
    source = live.views.attach_history(old.root)
    return live, source, native


async def test_recorded_snapshot_stays_immutable_when_original_grows_and_rejects_stale_source(recorded, workspace):
    live, source, native = recorded

    async with workspace.app() as ui:
        reader = ui.app.coordination_access.transcripts
        update = await reader.snapshot(KnownTranscript(str(live.root), ThreadIncarnationRecord("reader", 20.0).incarnation()),
                                       page_source=RecordedPageSource(source.key))
        assert isinstance(update.identity, RecordedTranscriptReadIdentity)
        assert decode_updates(encode_updates(update)) == (update,)
        with native.open("a") as output:
            output.write(json.dumps(assistant_entry("later recorded answer", id="answer-2", parent="answer-1")) + "\n")
        refreshed = await reader.publication(update)
        assert refreshed.identity.page_source == RecordedPageSource(source.key)
        assert refreshed.identity.thread.incarnation == source.provenance.threads["reader"].incarnation
        assert [event.text for event in refreshed.page.events] == ["recorded answer"]
        assert refreshed == update
        with pytest.raises(ReloadRequired, match="another recorded source"):
            await reader.publication(replace(refreshed, identity=replace(
                refreshed.identity, source=replace(source, original_root="another-source"))))
        live.bus.history.path.write_text("[]")
        with pytest.raises(HistoricalSourceChanged, match="detached"):
            await reader.publication(refreshed)


async def test_recorded_presentation_does_not_acquire_live_owner(recorded, workspace):
    live, source, _native = recorded
    presentation = live.views.thread_presentations(("reader",)).read("reader")
    identity = live.transcripts.capture_page_read("reader", page_source=RecordedPageSource(source.key)).identity
    agent = workspace.agents.detached_agent("authored")
    try:
        await agent.comms_consumer_class(agent, agent.session_id).consume_metadata(
            encode_updates(coordination_fact(live, "reader", worktree=workspace.project)))
        consumer = agent.thread_read()
        assert consumer.owner.authority.current
        assert consumer.owner.coordination.thread != identity.thread.incarnation
        shown = []
        consumer.settle(replace(presentation, read_identity=identity)).present(shown.append)
        assert len(shown) == 1 and shown[0].read_identity == identity
        assert TranscriptSnapshotUpdate.capture(live.transcripts, "reader",
                                                page_source=RecordedPageSource(source.key)).identity == identity
    finally:
        await agent.stop()


def test_known_transcript_requests_carry_the_page_operation_and_keep_root_at_the_envelope(recorded):
    live, source, _native = recorded
    scope = KnownTranscript(str(live.root), ThreadIncarnationRecord("reader", 20.0).incarnation())
    cursor = live.transcripts.capture_page_read("reader", page_source=RecordedPageSource(source.key)).read().after
    snapshot = scope.snapshot_request(position=EarlierThan(cursor), page_source=RecordedPageSource(source.key))
    assert snapshot.root == str(live.root)
    assert snapshot.operation == TranscriptPageRead(
        thread="reader", position=EarlierThan(cursor), page_source=RecordedPageSource(source.key))
    previous = NotPublished()
    update = scope.update_request(previous, position=LaterThan(cursor))
    assert update.root == str(live.root) and update.previous is previous
    assert update.operation == TranscriptPageRead(thread="reader", position=LaterThan(cursor))
