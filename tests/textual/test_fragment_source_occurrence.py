"""Textual-facing: the frontend's render-sized fragments retain each source occurrence.

One Pi reply's thinking parts share its position; Core's event ordinal distinguishes them
for the reader, details toggle and page lookup, while split parts keep that source identity.
"""

from agent_comms.transcript.transcript_events import (
    AssistantTranscript,
    ThinkingTranscript,
)

from toad.client.message_file_links import NO_PAGE_FILES
from toad.client.transcript_fragments import RenderBudget, transcript_fragments
from toad.widgets.transcript_fragments import TEXTUAL_FRAGMENT_CLASSES


def fragments(*events):
    return transcript_fragments(events, resolve_sent=lambda reports: {}, classes=TEXTUAL_FRAGMENT_CLASSES, files=NO_PAGE_FILES, owner="owner")


def test_thinking_parts_of_one_reply_have_distinct_keys():
    reply = 7
    built = fragments(
        ThinkingTranscript("First thought", position=reply, timestamp=0.0, ordinal=0),
        AssistantTranscript("Calling a tool", position=reply, timestamp=0.0, ordinal=1),
        ThinkingTranscript("Second thought", position=reply, timestamp=0.0, ordinal=2),
    )
    thoughts = [fragment for fragment in built if isinstance(fragment.events[0], ThinkingTranscript)]
    assert [fragment.events[0].text for fragment in thoughts] == ["First thought", "Second thought"]
    assert thoughts[0].key != thoughts[1].key
    assert len({fragment.key for fragment in built}) == len(built)


def test_every_part_of_one_long_event_shares_its_source_identity():
    paragraphs = "\n\n".join(f"Paragraph {index} " + "word " * 40 for index in range(12))
    reply = 3
    built = fragments(
        ThinkingTranscript("Short", position=reply, timestamp=0.0, ordinal=0),
        ThinkingTranscript(paragraphs, position=reply, timestamp=0.0, ordinal=1),
    )
    long_parts = built[1:]
    assert len(long_parts) > 1, "the long thought must split under the render budget"
    assert len(paragraphs) > RenderBudget().characters
    assert {part.source_identity for part in long_parts} == {long_parts[0].source_identity}
    assert long_parts[0].source_identity != built[0].source_identity
    assert len({fragment.key for fragment in built}) == len(built)


def test_folded_draft_text_changes_its_render_revision():
    """Several draft appends fold into one event; event count is not a render revision."""
    prefix, complete = (
        fragments(AssistantTranscript(text, position=9, timestamp=0.0))[0]
        for text in ("I’ll check because a", "I’ll check because a draft keeps growing")
    )

    assert len(prefix.events) == len(complete.events) == 1
    assert prefix.key == complete.key
    assert prefix.revision != complete.revision
