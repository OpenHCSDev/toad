"""Qt's live turn output: the shared turn code's blocks, drawn as history rows.

Textual mounts an `AgentResponse` or `AgentThought` widget for each live stream. Qt draws
the same block as a transcript fragment after the saved history (as it draws a CLI draft),
so it uses the row delegate, the sticky header and the reader's place like every other
row. A block's fragment is rebuilt from its text as fragments stream in; its `revision`
keys the row cache. Transcript-backed live blocks (`QtResponseBlock`, `QtThoughtBlock`,
`QtUserInputBlock`) inherit `SnapshotPresentation` so `BoundView` retires them only once
saved history actually covers them; local notes (`QtLiveBlock`) stay retained across commits.
"""

from __future__ import annotations

import itertools
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

from agent_comms.transcript.transcript_events import (
    AgentTextTranscript,
    ThinkingTranscript,
    TranscriptEvent,
    UserTranscript,
)

from toad.client.fragments import GrowsInPlace
from toad.client.transcript_fragments import SessionTextFragment
from toad.message_rows import Speaker
from toad.commit_claims import (
    CAPTURED_CLAIM,
    CommitClaim,
    LiveResponsePresentation,
    SnapshotPresentation,
    UserInputPresentation,
)
from toad.turn_presentation import LiveBlock


class LiveTurnHistoryHost(ABC):
    """Contract base for a Qt history window hosting live turn rows."""

    __slots__ = ()
    live_blocks: list[QtLiveBlock]

    @abstractmethod
    def drop_live(self, block: QtLiveBlock) -> None:
        ...

    @abstractmethod
    def live_changed(self) -> None:
        ...

    @abstractmethod
    def live_speaker(self) -> Speaker:
        """Whose session the live rows' text comes from."""


_serials = itertools.count(1)


@dataclass(kw_only=True)
class QtLiveFragment(GrowsInPlace, SessionTextFragment):
    """A live block's row: one transcript event of the session that grows in place, headed
    as saved history heads it."""


class QtLiveBlock(LiveBlock):
    """One live block in a Qt history window. Its position is negative, so its row key can
    never meet a saved event's. Plain `QtLiveBlock` holds no commit claim (matching Textual's
    `ErrorNote` / `MarkdownNote` / `TerminalTool`): local notes survive history commits."""

    event_kind: type[TranscriptEvent] = AgentTextTranscript

    def __init__(self, window: LiveTurnHistoryHost, text: str) -> None:
        self.window = window
        self.text = text
        self.finished = False
        self.revision = 0
        self.position = -next(_serials)
        self.timestamp = time.time()

    @property
    def is_attached(self) -> bool:
        return self in self.window.live_blocks

    @property
    def loading(self) -> bool:
        return not self.text.strip()

    def fragment(self) -> QtLiveFragment:
        event = self.event_kind(self.text, position=self.position, timestamp=self.timestamp)
        return QtLiveFragment(events=(event,), live_revision=self.revision,
                              speaker=self.window.live_speaker())

    async def append_fragment(self, fragment: str) -> None:
        self.text += fragment
        self.revision += 1
        self.window.live_changed()

    async def finish_stream(self) -> None:
        self.finished = True

    async def remove(self) -> None:
        self.window.drop_live(self)


class QtResponseBlock(LiveResponsePresentation, QtLiveBlock):
    """Live agent response row; saved history covering its claim retires it."""


class QtThoughtBlock(SnapshotPresentation, QtLiveBlock):
    event_kind = ThinkingTranscript


class QtUserInputBlock(UserInputPresentation, QtLiveBlock):
    """The user's input row, shown when the turn starts; saved history covering its claim replaces it."""

    event_kind = UserTranscript

    def __init__(self, window: LiveTurnHistoryHost, text: str, *, claim: CommitClaim = CAPTURED_CLAIM) -> None:
        super().__init__(window, text)
        self.claim = claim
        self.finished = True
