"""Declared application events and the lifetime of their subscribers."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Annotated, ClassVar
from weakref import WeakSet

from agent_comms.execution.acp_extension import (
    AgentCommsUpdate,
    NoQueueScope,
    QueueScope,
    RequestFailedUpdate,
)

from formbridge.publications import Subscription

from agent_comms.messaging.sent_message import AssignedSourceIdentity
from agent_comms.nominal.field_codec import AcpSessionId, FieldRepresentation, NoAcpSessionId, PathText
from agent_comms.presentation import ReadState

from metaclass_registry.declared_family import DeclaredFamily
from toad.acp.attachment_presentation import CursorPresentation, QueuePresentation
from toad.acp.status import ToolCallStatus
from toad.core.link_context_changed import (
    CoreEvent,
    CoreEventStream,
    LinkContextChanged,
    Publication,
)
from toad.live_output import OutputStream, ThoughtStream
from toad.plan import PlanItem
from toad.client.tab_identity import TabIdentity
from formbridge.operations import ExclusiveKind, OperationKind
from toad.project_link import AcpLogLink
from toad.turn_presentation import TurnPresentation

class ThreadInterestUpdate(OperationKind, ExclusiveKind):
    """Tells Core which threads the open views are interested in; a newer update supersedes one running."""


class CoalescingEvent(CoreEvent, declared_name=None):
    """A newer publication supersedes a queued one with an equal coalescing key.

    The native carrier still never replaces an intervening input or Comms update.
    """

    def coalescing_key(self) -> object:
        return type(self)

    def replaces(self, queued: CoreEvent) -> bool:
        return queued.keyed_as(self.coalescing_key())

    def keyed_as(self, key: object) -> bool:
        return self.coalescing_key() == key


@dataclass(frozen=True)
class ThreadIdentityChanged(CoalescingEvent):
    """The originating session's current thread or wire changed."""

    view: object

    def coalescing_key(self) -> object:
        return type(self), self.view


@dataclass(frozen=True)
class TypedTextEvent:
    """Event payload carrying a type tag and text content."""

    type: str
    text: str


@dataclass(frozen=True)
class Update(TypedTextEvent, CoreEvent):
    """The original stream owns grouping; its native block is not wire data."""

    stream: OutputStream


@dataclass(frozen=True)
class CommsUpdated(CoreEvent):
    """The original typed publication retains its emission-time context."""

    update: AgentCommsUpdate | QueuePresentation | CursorPresentation
    session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId()
    sequence: int | None = None
    recover_draft: bool = False
    queue_scope: QueueScope = field(default_factory=NoQueueScope)

    def accepted_by(self, handler: object, message: Publication) -> bool:
        return (handler.agent_binding.accepts_message(message)
                and handler.turns.owner.accepts_update(self.update))


@dataclass(frozen=True)
class Plan(CoreEvent):
    """An ordered snapshot of the original accepted plan items."""

    entries: list[PlanItem]


class ToolCallWireBackend(
    DeclaredFamily,
    affix="ToolCallWireBackend",
    discovery_package="toad.acp.sdk_boundary",
):
    """ACP SDK codec backing `ToolCallWire`, discovered on first wire encode/decode."""

    @classmethod
    def active(cls) -> type[ToolCallWireBackend]:
        backend, = cls.members_with(cls)
        return backend

    @classmethod
    @abstractmethod
    def encode(cls, value: ToolCallStatus) -> object: ...

    @classmethod
    @abstractmethod
    def decode(cls, value: object) -> ToolCallStatus: ...

    @classmethod
    @abstractmethod
    def schema(cls) -> dict: ...


class ToolCallWire(FieldRepresentation):
    """The SDK's status selects its existing nominal owner once at ingress."""

    @classmethod
    def encode(cls, value: ToolCallStatus) -> object:
        return ToolCallWireBackend.active().encode(value)

    @classmethod
    def decode(cls, value: object) -> ToolCallStatus:
        return ToolCallWireBackend.active().decode(value)

    @classmethod
    def schema(cls) -> dict:
        return ToolCallWireBackend.active().schema()


@dataclass(frozen=True)
class ToolCall(CoreEvent):
    """The original tool owner assembled this exact SDK call snapshot."""

    tool_call: Annotated[ToolCallStatus, ToolCallWire]
    scope: AssignedSourceIdentity | None = None

    def in_native_source(self, scope):
        if self.scope is None:
            return scope is None
        return scope is not None and scope.same_publication_source(self.scope)


@dataclass(frozen=True)
class SessionChangedEvent(CoreEvent):
    """Invalidate a session projection; SessionTracker owns the current details."""

    identity: TabIdentity


@dataclass(frozen=True)
class SessionClosedEvent(SessionChangedEvent):
    """The original session was removed from SessionTracker."""


@dataclass(frozen=True)
class SessionSelected(CoreEvent):
    """The original application completed this mode transition."""

    mode_name: str
    previous_mode: str

    def refreshes(self, screen: object) -> bool:
        """Only the arriving tab: a switch is not news to the tabs left behind."""
        return screen.is_current


@dataclass(frozen=True)
class OpenTabsChanged(CoalescingEvent):
    """Read the open sessions and tab order again.

    No transition payload belongs to this invalidation. Its receivers read the
    currently open sessions; adjacent requests need one publication, not another
    traversal for each busy recipient.
    """


@dataclass(frozen=True)
class TabHistoryChanged(CoreEvent):
    """The original TabOrder changed its navigation history."""


@dataclass(frozen=True)
class NamedThreadRowsChanged(CoreEvent):
    """The named rows changed; tab membership belongs to OpenTabsChanged."""

    names: frozenset[str] = field()


@dataclass(frozen=True)
class ThreadRowStateChanged(NamedThreadRowsChanged):
    """App-owned state changed these thread rows."""


@dataclass(frozen=True)
class CoordinationObserved(CoalescingEvent):
    """Core's stores changed; NoRevision requests a first read without a service.

    Consumers ask the revision what changed (Core answers) instead of
    re-reading every store on every observation.
    """

    revision: ReadState


@dataclass(frozen=True)
class SidebarPresented(CoalescingEvent):
    """The sidebar's current observation is ready for every view of its counts."""


@dataclass(frozen=True)
class TeamHudFailed(CoalescingEvent):
    """Team rows are unavailable; the page retains its last good frame."""

    error: Exception


@dataclass(frozen=True)
class ExternalTranscriptChanged(CoalescingEvent):
    """A CLI published text; its open transcript reads the current source."""


@dataclass(frozen=True)
class Thinking(TypedTextEvent, CoreEvent):
    stream: ThoughtStream = field(default_factory=ThoughtStream)


@dataclass(frozen=True)
class UserMessage(TypedTextEvent, CoreEvent):
    """An accepted external user chunk; history keeps its original authority."""


@dataclass(frozen=True)
class SessionInfoUpdate(CoreEvent):
    """The agent supplied a title; a null title is an external ACP value."""

    title: str | None


@dataclass(frozen=True)
class SessionTitleChanged(CoreEvent):
    name: str


@dataclass(frozen=True)
class SessionThreadTitle(CoreEvent):
    """The coordination thread presented a title for this session.

    A name the user chose outranks it; consumers keep the user's name and
    adopt this one only where the user has not named the session.
    """

    title: str


@dataclass(frozen=True)
class SessionSubtitleChanged(CoreEvent):
    subtitle: str


@dataclass(frozen=True)
class SessionAgentAttached(CoreEvent):
    """The selected session's operational agent is now attached."""


@dataclass(frozen=True)
class ThreadRowsChanged(NamedThreadRowsChanged):
    """The observed model's original change set, under its source root."""

    root: str

    def subscribers(self, stream: CoreEventStream):
        for thread in self.names:
            yield from stream.thread_subscriptions.get((self.root, thread), ())
        yield from super().subscribers(stream)


@dataclass(frozen=True)
class ObservedServiceChanged(LinkContextChanged):
    """The access owner attached a replacement service, not just new references."""


@dataclass(frozen=True)
class SessionPathChanged(CoreEvent):
    path: str


@dataclass(frozen=True)
class InputDispositionsChanged(CoreEvent):
    """Invalidate delivery display; the producer ledger owns its contents."""


@dataclass(frozen=True)
class RequestPermission(CoreEvent):
    """The original permission controller has requests to present."""


@dataclass(frozen=True)
class RejectedSessionUpdate(CoreEvent):
    """The ACP boundary excluded an invalid external notification."""


@dataclass(frozen=True)
class UpdateStatusLine(CoreEvent):
    """The original agent's ContextMeasurement changed."""


@dataclass(frozen=True)
class ConfigurationChanged(CoreEvent):
    """The original agent's configuration changed."""


@dataclass(frozen=True)
class AvailableCommandsUpdate(CoreEvent):
    """The original controller's advertised commands changed."""


@dataclass(frozen=True)
class McpClientStopped(CoreEvent):
    """The attached agent's owning connection stopped."""


@dataclass(frozen=True, kw_only=True)
class AgentReady(CoreEvent):
    """The original ACP session handshake completed."""

    session_id: AcpSessionId
    reconnected: bool = False


class AgentFail(CoreEvent):
    """Failure feedback; its source owns any persistent presentation."""

    message: str
    details: str

    async def present_session(self, view) -> None:
        """Specialized setup/help feedback survives the session's failure label."""
        await self.present(view)

    async def present(self, view: TurnPresentation) -> None:
        await view.present_error_note(self.message, self.details)


@dataclass(frozen=True)
class TextAgentFail(AgentFail):
    """A failure without a saved journal row owns its visible notice."""

    message: str
    details: str = ""


class HelpAgentFail(TextAgentFail):
    @property
    @abstractmethod
    def help_text(self) -> str: ...

    async def present(self, view: TurnPresentation) -> None:
        await super().present(view)
        await view.present_help_note(self.help_text)

class UnsupportedResumeAgentFail(HelpAgentFail):
    help_text = """## Agent does not support resume

The agent or ACP adapter does not support resuming sessions.

Try updating to see if support has been added.

- Exit the app, and run `toad` again
- Select the agent and hit ENTER
- Click the dropdown, select "Update" or "Install" again
- Repeat the process to update the ACP adapter (if required)

If that fails, ask for help in [Discussions](https://github.com/batrachianai/toad/discussions)!
"""


class FailureLog(AgentFail):
    """Log access shared by failures without copying their feedback."""

    log_path: Path

    async def show_log(self, view: TurnPresentation) -> None:

        await view.present_log_link(AcpLogLink.markdown(self.log_path))


@dataclass(frozen=True)
class LogAgentFail(FailureLog, TextAgentFail):
    log_path: Annotated[Path, PathText] = field(kw_only=True)

    async def present_session(self, view) -> None:
        # MainScreen presents the current terminal failure. Retain its journal
        # link, not a second error panel that outlives a recovered session.
        await self.show_log(view)

    async def present(self, view) -> None:
        await super().present(view)
        await self.show_log(view)


@dataclass(frozen=True)
class RequestAgentFail(FailureLog):
    """The decoded request failure asks its source where feedback belongs."""

    update: RequestFailedUpdate
    log_path: Annotated[Path, PathText]

    @property
    def message(self) -> str:
        return self.update.failure.title

    @property
    def details(self) -> str:
        return self.update.failure.feedback

    async def present(self, view) -> None:
        if not self.update.source.retained_in_history:
            await super().present(view)
            await self.show_log(view)
            return
        # message_end precedes the journal append. The existing source observer
        # resolves the saved row and its time; this event mounts no tail copy.
        view.transcript.require_commit()
        # Session inspection keeps ACP log access independent of delivery notices.


@dataclass(eq=False)
class ThreadChangeSubscription(Subscription):
    """One live thread scope owns both delivery and observation interest."""

    stream: CoreEventStream
    scope: tuple[str, str] = field(kw_only=True)

    @cached_property
    def bucket(self) -> WeakSet[Subscription]:
        return self.stream.thread_subscriptions.setdefault(self.scope, WeakSet())

    def bucket_opened(self) -> None:
        publisher = self.stream.publisher
        publisher.app.run_operation(ThreadInterestUpdate, publisher.update_thread_interest)

    def bucket_emptied(self) -> None:
        self.bucket_opened()
