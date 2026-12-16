"""Shared conversation identity and Core-read behavior.

The channel, direct-message and #all kinds own stable destinations, page reads,
sidebar interest, member resolution, status and the feed toggles here, and pick which
activity strip and prompt their view draws; each toolkit's view draws them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import ClassVar

from agent_comms.messaging.channel_targets import (
    ChannelTarget,
    IncarnationPersonalChannelTarget,
    IncarnationThreadTarget,
    NamedTarget,
    PersonalChannelTarget,
    ThreadTarget,
)
from agent_comms.messaging.channels import AllChannel
from agent_comms.messaging.display_references import (
    ChannelReferenceReader,
    DisplayReference,
    ThreadNames,
    ThreadReferenceReader,
)
from agent_comms.messaging.mentions import MentionCandidate
from agent_comms.messaging.message_page import MessagePage, PageBounds
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.transport.tools.sidebar import (
    CommsChannelTool,
    CommsConversationPageTool,
    CommsThreadConfigurationTool,
)
from agent_comms.ui_model.sidebar import SidebarModel, SidebarObservation

from metaclass_registry.declared_family import DeclaredFamily
from toad.client.bus_identity import BoundBusIdentity
from toad.thread_sidebar_declarations import ChannelSidebarPanel, DmSidebarPanel, ThreadSidebarPanel
from toad.client.submission import MessageDestination
from toad.client.conversation_capabilities import (
    ConversationActivity,
    ConversationNavigation,
    ConversationSource,
)
from toad.client.referenced_core import ReferencedCore
from toad.status_thread import NoStatusThread, StatusThread


class ConversationKind(MessageDestination, DeclaredFamily, affix="Conversation"):
    """A conversation on the bus: identity, routing, Core reads, and which activity strip
    and prompt its view draws. Nothing here imports a toolkit."""

    @abstractmethod
    def compose_activity(self, view: ConversationActivity) -> Iterator: ...

    @abstractmethod
    def prompt(self, view: ConversationActivity): ...

    @abstractmethod
    def composer_kind(self, view: ConversationActivity) -> type: ...

    @property
    def initial_placeholder(self) -> str:
        return ""

    @property
    @abstractmethod
    def initial_label(self) -> str: ...

    @property
    @abstractmethod
    def input_scope(self) -> str: ...

    @abstractmethod
    def destination(self, references: ThreadNames) -> NamedTarget: ...

    def navigation_name(self, references: ThreadNames) -> str:
        """Navigation/settings address: uses observed names when read, else the birth name."""
        return self.destination(references).name

    @abstractmethod
    def retained_target(self) -> NamedTarget: ...

    def sidebar_threads(self):
        return ()

    def sidebar_panel_types(self):
        return ()

    def relationship_identity(self, root: str, peer):
        return peer

    def threads_needed(self, source, me: str):
        return ()

    def channels_needed(self, root: str):
        return ()

    @classmethod
    async def toggle_irc(cls, screen: ConversationNavigation) -> None:
        await screen.show_feed()

    @classmethod
    async def toggle_dm(cls, screen: ConversationNavigation) -> None:
        await screen.show_direct_messages()

    @classmethod
    def view_identity(cls, key: CommsViewKey):
        return key

    def page(self, source: ConversationSource, bounds: PageBounds) -> MessagePage:
        return source.core.call(CommsConversationPageTool(
            conversation=self.retained_target(), project=source.project, bounds=bounds))

    @classmethod
    @abstractmethod
    def resolve(cls, source, me: str, name: str): ...

    def label(self, references: ThreadNames) -> str:
        return self.destination(references).name

    def presented_label(self, references: ThreadNames, sidebar: SidebarModel) -> str:
        """How this conversation is labelled when a live sidebar model is available."""
        del sidebar
        return self.label(references)

    def status_thread(self, root: Path, access) -> StatusThread:
        return NoStatusThread()

    def cancel_target(self) -> ThreadIncarnation | None:
        """The managed thread incarnation whose active turn this conversation can stop;
        channels have none, while a direct message names its peer."""
        return None

    def historical_sessions(self, create_view: partial, references: ThreadNames):
        return create_view()

    @abstractmethod
    def unread(self, observation: SidebarObservation): ...

    def send_target(self) -> NamedTarget:
        return self.retained_target()

    def read_only(self, source: ReferencedCore) -> bool:
        return False

    @classmethod
    @abstractmethod
    async def update_mentions(cls, view: ConversationActivity, source) -> None: ...

    @abstractmethod
    def status_text(self, source, *, read_only: bool) -> str:
        """The status line this conversation shows. Blocking (a direct message asks Core), so a
        caller runs it on a worker through the preparation owner, as `compose_access`."""

    @classmethod
    def seen_page(cls, seen):
        if not seen:
            return None
        page = seen[0].evidence
        marked = tuple(fragment for fragment in seen if fragment.evidence is page)
        return page.select(fragment.message.seq for fragment in marked), marked


@dataclass(frozen=True)
class ConversationAddress:
    """Address pairing a bus root with a conversation kind."""

    root: str
    conversation: ConversationKind


@dataclass(frozen=True)
class CommsViewKey(ConversationAddress):
    """A conversation on one bus: its tab is the owner's view of it, whichever tab opened it."""


@dataclass(frozen=True)
class ChannelViewAddress(ConversationAddress, BoundBusIdentity):
    show_thread_controls: ClassVar[bool] = False

    def relationship_name(self) -> str:
        return self.conversation.retained_target().name

    def relationship_extra_entries(self, panel, line):
        return ()


@dataclass(frozen=True)
class ResolvedConversation:
    viewer: str
    conversation: ConversationKind
    participants: tuple[ThreadIncarnation, ...] = ()


class ChannelHistory(ConversationKind, declared_name=None):
    """A conversation in a channel, whatever holds which channel it is (`target`)."""

    target: ChannelTarget

    def compose_activity(self, view: ConversationActivity) -> Iterator:
        return view.compose_channel_activity()

    def prompt(self, view: ConversationActivity):
        return view.channel_prompt(self.initial_placeholder)

    def composer_kind(self, view: ConversationActivity) -> type:
        return view.channel_prompt_kind()

    @property
    def initial_label(self) -> str:
        return self.target.name

    @property
    def input_scope(self) -> str:
        return self.target.name

    def destination(self, references: ThreadNames) -> ChannelTarget:
        return self.target

    def retained_target(self) -> ChannelTarget:
        return self.target

    def channels_needed(self, root: str):
        return ((root, self.target.name),)

    @classmethod
    def view_identity(cls, key: CommsViewKey):

        return ChannelViewAddress(key.root, key.conversation)

    def status_text(self, source: ReferencedCore, *, read_only: bool) -> str:
        return self.read_only_reason if read_only else ""

    @property
    def initial_placeholder(self) -> str:
        return f"Message {self.target.name}"

    def read_only(self, source: ReferencedCore) -> bool:
        listed = source.listed_channel(self.target.name)
        if listed is not None:
            return listed.read_only
        return source.core.call(CommsChannelTool(name=self.target.name)).read_only

    @classmethod
    async def update_mentions(cls, view: ConversationActivity, source: ReferencedCore):
        await view.update_channel_mentions(source)

    def mention_candidates(self, answer: SidebarObservation) -> tuple[MentionCandidate, ...]:
        """The threads this channel's composer offers after an @, from the observer's
        current sidebar answer; it reads Core, so it runs off the UI loop."""
        snapshot = answer.require_snapshot()
        return snapshot.mention_candidates(self.destination(snapshot.references).name)


class ConversationLabel(ABC):
    """A conversation tab's label: its formatted current name, or that name marked gone."""

    @abstractmethod
    def format(self, name: str) -> str: ...

    def current(self, reference: DisplayReference) -> str:
        return self.format(reference.name)

    def retired(self, reference: DisplayReference) -> str:
        return f"{self.format(reference.name)} (gone)"


class ChannelLabel(ConversationLabel, ChannelReferenceReader[str]):
    """A listed #channel tab: its name while declared, marked gone once retired."""

    def format(self, name: str) -> str:
        return name


CHANNEL_LABEL = ChannelLabel()


@dataclass(frozen=True)
class ChannelConversation(ChannelHistory):
    target: ChannelTarget

    def sidebar_panel_types(self):
        return ThreadSidebarPanel.members_with(ChannelSidebarPanel)

    def relationship_identity(self, root: str, peer):
        return ChannelViewAddress(root, self)

    def label(self, references: ThreadNames) -> str:
        return references.channel(self.target.name).read(CHANNEL_LABEL)

    def unread(self, observation: SidebarObservation):
        return observation.listed_channel_unread(self.target)

    @classmethod
    def resolve(cls, source: ReferencedCore, me: str, name: str) -> ResolvedConversation:
        # Listed channels already live in the live sidebar observation, avoiding both
        # CommsChannelTool and CommsRegistrySliceTool round trips on remote opens.
        target = ChannelTarget(name)
        listed = source.listed_channel(target.name)
        channel_name = listed.name if listed is not None else source.core.call(CommsChannelTool(name=target.name)).name
        return ResolvedConversation(source.canonical_viewer(me), cls(ChannelTarget(channel_name)))


class ThreadConversationLabel(ConversationLabel, ThreadReferenceReader[str]):
    """A conversation label that resolves thread display names from observed references."""


class PeerLabel(ThreadConversationLabel):
    """A DM tab names its peer; a retired birth keeps its recorded name, marked gone."""

    def format(self, name: str) -> str:
        return f"@{name}"


PEER_LABEL = PeerLabel()


@dataclass(frozen=True)
class DmConversation(ConversationKind):
    peer: ThreadIncarnation

    @property
    def initial_label(self) -> str:
        return PEER_LABEL.format(self.peer.name) if self.peer.name else "Direct messages"

    def compose_activity(self, view: ConversationActivity) -> Iterator:
        return view.compose_peer_activity(self.peer)

    def prompt(self, view: ConversationActivity):
        return view.message_prompt()

    def composer_kind(self, view: ConversationActivity) -> type:
        return view.message_prompt_kind()

    @property
    def input_scope(self) -> str:
        return self.peer.require_recorded().lookup

    def destination(self, references: ThreadNames) -> ThreadTarget:
        """Where a send goes: the peer's birth answers, so a successor reusing its name never
        receives the old peer's messages."""
        return references.thread(self.peer).target()

    def navigation_name(self, references: ThreadNames) -> str:
        return references.known_thread_name(self.peer)

    def retained_target(self) -> IncarnationThreadTarget:
        return IncarnationThreadTarget(self.peer)

    def status_thread(self, root: Path, access) -> StatusThread:
        return StatusThread.for_conversation(root, self, access)

    def cancel_target(self) -> ThreadIncarnation | None:
        return self.peer

    def historical_sessions[View](self, create_view: partial[View], references: ThreadNames) -> View:
        return create_view(name=self.destination(references).name)

    @classmethod
    async def toggle_dm(cls, screen: ConversationNavigation) -> None:
        await screen.return_to_view()

    def sidebar_threads(self):
        return (self.peer,)

    def sidebar_panel_types(self):
        return ThreadSidebarPanel.members_with(DmSidebarPanel)

    def threads_needed(self, source: ReferencedCore, me: str):
        return source.viewer_incarnation(me), self.peer

    def unread(self, observation: SidebarObservation):
        """The peer's name and its count come from the observation's one cut, by birth."""
        return observation.peer_unread(self.peer)

    @classmethod
    def resolve(cls, source: ReferencedCore, me: str, name: str) -> ResolvedConversation:
        snapshot = source.registry_for(me, name)
        viewer = snapshot.require(me)
        resolved = ThreadTarget(name).resolve(snapshot, lambda channel: source.core.call(CommsChannelTool(name=channel)))
        peer = resolved.thread.incarnation
        return ResolvedConversation(viewer.name, cls(peer), (viewer.incarnation, peer))

    def label(self, references: ThreadNames) -> str:
        return references.thread(self.peer).read(PEER_LABEL)

    def presented_label(self, references: ThreadNames, sidebar: SidebarModel) -> str:
        if (row := sidebar.thread_row(self.peer)) is not None:
            return PEER_LABEL.format(row.title)
        return self.label(references)

    @classmethod
    async def update_mentions(cls, view: ConversationActivity, source: ReferencedCore) -> None:
        """Direct-message composers have no channel mention roster."""

    def status_text(self, source: ReferencedCore, *, read_only: bool) -> str:
        """Core's configuration answer for the thread this DM names."""
        thread = self.destination(source.references()).name
        return source.core.call(CommsThreadConfigurationTool(thread=thread)).status_label


class PersonalChannelLabel(ThreadConversationLabel):
    """A thread's own channel is named by its owner; a retired birth's is marked gone."""

    def format(self, name: str) -> str:
        return PersonalChannelTarget.address(name)


PERSONAL_CHANNEL_LABEL = PersonalChannelLabel()


@dataclass(frozen=True)
class PersonalConversation(ChannelHistory):
    """A thread's own channel, held by its owner's birth: it follows a rename, and never reads a
    successor's channel."""

    owner: ThreadIncarnation

    @property
    def initial_label(self) -> str:
        return PERSONAL_CHANNEL_LABEL.format(self.owner.name) if self.owner.name else super().initial_label

    @property
    def target(self) -> IncarnationPersonalChannelTarget:
        return IncarnationPersonalChannelTarget(self.owner)

    def threads_needed(self, source: ReferencedCore, me: str):
        return (self.owner,)

    def channels_needed(self, root: str):
        return ()

    def destination(self, references: ThreadNames) -> ChannelTarget:
        return PersonalChannelTarget(PersonalChannelTarget.address(references.thread(self.owner).name))

    def navigation_name(self, references: ThreadNames) -> str:
        return PersonalChannelTarget.address(references.known_thread_name(self.owner))

    def label(self, references: ThreadNames) -> str:
        return references.thread(self.owner).read(PERSONAL_CHANNEL_LABEL)

    def unread(self, observation: SidebarObservation):
        return observation.personal_unread(self.owner)

    @classmethod
    def resolve(cls, source: ReferencedCore, me: str, name: str) -> ResolvedConversation:
        owner = PersonalChannelTarget.bare_name(name)
        registry = source.registry_for(me, owner)
        owner_incarnation = registry.require(owner).incarnation
        return ResolvedConversation(
            registry.canonical_name(me), cls(owner_incarnation), (owner_incarnation,))


class IrcConversation(ChannelConversation):
    """The #all feed, drawn as a channel."""

    @classmethod
    async def toggle_irc(cls, screen: ConversationNavigation) -> None:
        await screen.return_to_view()

    def label(self, references: ThreadNames) -> str:
        return f"{self.target.name} · all comms"

    initial_placeholder = "Message #all (broadcast)"

    def send_target(self) -> ChannelTarget:
        return AllChannel.target()
