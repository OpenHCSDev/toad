"""Every message collapses under its header, whether or not it came over the bus."""

from __future__ import annotations

import pytest
from agent_comms.transcript.transcript_events import AgentTextTranscript, ThinkingTranscript, UserTranscript
from agent_comms.messaging.routing import MessageRoute, TurnRouting

from toad.client.fragments import BusMessageHistoryFragment, HistoryFragment, PartPosition, Shown
from toad.client.line_blocks import Divider, Summary
from toad.client.transcript_fragments import SessionTextFragment, ThinkingTranscriptFragment, TranscriptFragment
from toad.message_rows import ThreadSpeaker


def part(event, position):
    return SessionTextFragment((event,), part_position=position, speaker=ThreadSpeaker("owner"))


@pytest.mark.parametrize("kind", (AgentTextTranscript, UserTranscript))
def test_text_messages_disclose_and_collapse_as_bus_messages_do(kind):
    event = kind("The first line.\n\nAnd a second paragraph.", position=1, timestamp=0.0)
    (only,) = PartPosition.sequence(1)
    message = part(event, only)
    header = next(block for block in message.line_blocks if isinstance(block, Divider))
    assert header.label.startswith("▼ ") and header.rule_link == message.collapse_link
    assert message.in_flow_collapse_link() == message.header_collapse_link() == message.collapse_link
    assert message.pinned_dividers == (header,)
    message.request_show(Shown(collapsed=True))
    collapsed = message.line_blocks
    assert collapsed[-2].label.startswith("▶ ") and isinstance(collapsed[-1], Summary)
    assert "The first line." in "".join(span.text for span in collapsed[-1].spans)


def test_a_collapsed_messages_later_parts_draw_nothing_and_still_pin():
    event = AgentTextTranscript("Long text", position=1, timestamp=0.0)
    first, last = (part(event, position) for position in PartPosition.sequence(2))
    for fragment in (first, last):
        fragment.request_show(Shown(collapsed=True))
    assert first.has_blocks and first.line_blocks
    assert not last.has_blocks and last.line_blocks == ()
    assert last.in_flow_collapse_link() is None and last.header_collapse_link() == last.collapse_link
    assert last.pinned_dividers[0].label.startswith("▶ ")


def test_a_fragment_of_no_message_has_nothing_to_collapse():
    thinking = ThinkingTranscriptFragment((ThinkingTranscript("hm", position=1, timestamp=0.0),))
    assert thinking.message_header == () and thinking.header_collapse_link() is None
    assert thinking.pinned_dividers == ()


def test_the_collapse_has_one_owner():
    for name in ("disclosed_header", "header_collapse_link", "in_flow_collapse_link", "pinned_dividers",
                 "collapsed_summary"):
        assert name in vars(HistoryFragment)
        assert name not in vars(BusMessageHistoryFragment) and name not in vars(TranscriptFragment)


def test_a_threads_own_text_is_headed_by_who_said_it_and_when():
    """Every message draws one header with its time: a thread's own session text included,
    never a bare "Agent" or "User". Text it only wrote names no recipient, even in a turn
    that answers someone; only a bus message was delivered."""
    answering = TurnRouting(reply=MessageRoute("owner", ("tristan",)))
    answered = SessionTextFragment(
        (AgentTextTranscript("Done.", position=1, timestamp=0.0, routing=answering),), speaker=ThreadSpeaker("owner"))
    said = SessionTextFragment((AgentTextTranscript("Done.", position=1, timestamp=0.0),), speaker=ThreadSpeaker("owner"))
    put = SessionTextFragment((UserTranscript("Go.", position=1, timestamp=0.0),), speaker=ThreadSpeaker("owner"))

    assert [fragment.message_header[0].label for fragment in (answered, said, put)] == [
        "owner", "owner", "owner <── input"]
