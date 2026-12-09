"""Qt's live rows head a session's text as saved history heads it: the thread's name and the
time, never nothing. A live row that drew no header, or no text, would vanish mid-turn."""

from __future__ import annotations

from toad.client.fragment_parts import Shown
from toad.message_rows import ThreadSpeaker
from toad.qt.live_turn import LiveTurnHistoryHost, QtResponseBlock, QtUserInputBlock


class LiveHost(LiveTurnHistoryHost):
    """A history window as live rows see it: whose session it shows."""

    def __init__(self) -> None:
        self.live_blocks = []

    def drop_live(self, block) -> None:
        self.live_blocks.remove(block)

    def live_changed(self) -> None:
        """Nothing is drawn here."""

    def live_speaker(self) -> ThreadSpeaker:
        return ThreadSpeaker("owner")


def test_qt_live_text_and_input_are_headed_and_drawn_like_saved_history():
    host = LiveHost()
    response = QtResponseBlock(host, "Working on it.").fragment()
    given = QtUserInputBlock(host, "Go.").fragment()

    assert [row.message_header[0].label for row in (response, given)] == ["owner", "owner <── input"]
    assert any("Working on it." in block.selection_text for block in response.blocks(Shown()))
    assert any("Go." in block.selection_text for block in given.blocks(Shown()))
