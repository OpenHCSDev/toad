"""The goal editor's @ mentions: the sidebar's threads, read when the editor opens and again
on every sidebar answer while it is open. Textual's `GoalEdit` and Qt's `QtGoalEdit` inherit
this; each frontend says only how its events arrive (its `CoreObserverDispatch` receiver) and
on which loop the first read runs (`run_mention_read`)."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Awaitable, Callable

from agent_comms.messaging.mentions import MentionCandidate
from formbridge.operations import ExclusiveKind, OperationKind
from metaclass_registry.mro_dispatch import handles

from toad.client.mention_completion import MentionEditor
from toad.client.subscribers import CoreObserverDispatch
from toad.core import events as core_events


class GoalMentionRead(OperationKind, ExclusiveKind):
    """Reads the sidebar's threads for the goal editor; a newer read supersedes it."""


class GoalEditorMentions(CoreObserverDispatch):
    """Offer the sidebar's threads after an @ in the goal editor, and follow each sidebar
    answer while the editor is open. A snapshot taken when it opened stayed empty if the
    sidebar had not answered yet, and the editor offered no completions until it was closed.
    The frontend's editor is a view of its application (`self.app`), which reads the sidebar."""

    editor: MentionEditor

    def open_mentions(self) -> None:
        """The editor opened: follow the sidebar from now on, and read what it shows now."""
        self.observe_core(self.app.coordination_access.events)
        self.run_mention_read(self.read_mentions)

    @abstractmethod
    def run_mention_read(self, read: Callable[[], Awaitable[None]]) -> None:
        """Run the first read (a `GoalMentionRead`) on this frontend's loop, ending with the editor."""

    @handles(core_events.SidebarPresented)
    async def sidebar_presented(self, event: core_events.SidebarPresented) -> None:
        await self.read_mentions()

    async def read_mentions(self) -> None:
        app = self.app
        observed = await app.preparation.run_thread(app.coordination_access.observation.observed)
        self.editor.set_mention_candidates(tuple(
            MentionCandidate(row.name, row.title) for row in observed.sidebar.threads.rows.values()))
