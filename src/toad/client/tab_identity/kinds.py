"""Each tab kind carries the typed key and the operation that reopens it."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from python_introspect.nominal.field_codec import PathText
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_identity import ThreadIncarnation

from toad.acp.agent_log import AgentLog
from toad.client.conversation import ConversationKind
from toad.client.agents import AgentNotFound
from toad.client.tab_identity import (
    EMPTY_RESTORE_BATCH,
    SessionTabIdentity,
    TabIdentity,
    TabRestoreBatch,
    TabTargetGone,
)
from metaclass_registry.declared_family import DeclaredFamily



class HistoryOrigin(DeclaredFamily, affix="HistoryOrigin"):
    """The opener a saved conversation tab recorded."""

@dataclass(frozen=True)
class WelcomeHistoryOrigin(HistoryOrigin):
    """Opened from the welcome view."""

@dataclass(frozen=True)
class SessionHistoryOrigin(HistoryOrigin):
    """Opened from an agent or mailbox tab."""

    identity: SessionTabIdentity

@dataclass(frozen=True)
class AcpTab(SessionTabIdentity):
    key: int

    async def entry(self, navigation, batch: TabRestoreBatch = EMPTY_RESTORE_BATCH):
        database = await navigation.app.get_db()
        saved = await database.session_get(self.key)
        if saved is None:
            raise TabTargetGone(self, f"Saved ACP session {self.key} no longer exists")
        try:
            project = Checkout.checked(saved.meta_json.cwd.require_present().path)
        except ValueError as error:
            raise TabTargetGone(self, f"Saved ACP session {self.key}: {error}") from error
        try:
            return await navigation.launch_entry(
                saved.agent_identity,
                agent_session_id=saved.agent_session_id,
                session_pk=self.key,
                project=project,
            )
        except AgentNotFound as error:
            raise TabTargetGone(self, str(error)) from error


@dataclass(frozen=True)
class MailboxTab(SessionTabIdentity):
    key: ThreadIncarnation
    root: str

    def registry_names_for(self, root: str) -> tuple[str, ...]:
        return (self.key.name,) if self.root == root else ()

    async def entry(self, navigation, batch: TabRestoreBatch = EMPTY_RESTORE_BATCH):
        return await navigation.mailbox_entry(self, batch)


@dataclass(frozen=True)
class HistoryTab(TabIdentity):
    """A conversation tab saved when it still belonged to the session that opened it. Saved
    workspaces hold these rows, so they decode; each reopens nowhere and is removed."""

    key: ConversationKind
    owner: HistoryOrigin
    root: str

    async def entry(self, navigation, batch: TabRestoreBatch = EMPTY_RESTORE_BATCH):
        raise TabTargetGone(self, "saved when conversation tabs belonged to a session; reopen it from the sidebar")


@dataclass(frozen=True)
class CommsTab(TabIdentity):
    """A conversation on one bus, as the owner views it."""

    key: ConversationKind
    root: str

    def retired_targets_for(self, observed, viewer: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        if not observed.observes(self.root):
            return (), ()
        participants = self.key.threads_needed(observed, viewer)
        channels = tuple(target for _, target in self.key.channels_needed(self.root))
        return participants, channels

    async def entry(self, navigation, batch: TabRestoreBatch = EMPTY_RESTORE_BATCH):
        return await navigation.history_entry(self, batch)


@dataclass(frozen=True)
class PreviewTab(TabIdentity):
    key: Annotated[Path, PathText]

    async def entry(self, navigation, batch: TabRestoreBatch = EMPTY_RESTORE_BATCH):
        if not await navigation.app.preparation.run_thread(self.key.exists):
            raise TabTargetGone(self, f"Preview file no longer exists: {self.key}")
        return navigation.preview_entry(self)

    def declarations(self) -> tuple[object, ...]:
        """A file an agent's ACP log writes shows as that log before it shows as a file."""
        return ((AgentLog,) if AgentLog.writes(self.key) else ()) + super().declarations()
