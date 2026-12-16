"""Attachment freshness for already-decoded producer-owned observations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import ClassVar, TypeVar

from agent_comms.execution.acp_extension import (
    CursorEnvelope,
    QueueChangedUpdate,
    QueueScope,
)
from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId
from agent_comms.transport.attachment_scope import CursorScope

from toad.private_native_cursor import (
    CursorStatus,
    PendingCursorStatus,
    UnavailableCursorStatus,
)

T = TypeVar("T")
AttachmentValue = CursorEnvelope | QueueChangedUpdate


class AttachmentState(ABC):
    @classmethod
    @abstractmethod
    def project(
        cls,
        current: AttachmentValue | None,
        *,
        available: Callable[[AttachmentValue], T],
        pending: T,
        unavailable: T,
    ) -> T: ...


class PendingAttachment(AttachmentState):
    @classmethod
    def project(cls, current, *, available, pending, unavailable):
        return pending


class UnavailableAttachment(AttachmentState):
    @classmethod
    def project(cls, current, *, available, pending, unavailable):
        return unavailable


class AvailableAttachment(AttachmentState):
    @classmethod
    def project(cls, current, *, available, pending, unavailable):
        if current is None:
            raise RuntimeError("Available attachment has no projection")
        return available(current)


class Trust(ABC):
    """How far an attachment's evidence can be trusted. Each step down holds until the event
    that retires it: a successful binding retires a quarantine, a new request retires
    uncertainty, and nothing retires lost evidence."""

    settled_state: ClassVar[type[AttachmentState]] = UnavailableAttachment

    @classmethod
    def prepare_retry(cls, buffer: list) -> None:
        pass

    @classmethod
    def rejects_bind(cls, newer_than_floor: bool) -> bool:
        return newer_than_floor

    @classmethod
    def accepts_callback(cls, pending: bool) -> bool:
        return pending

    @classmethod
    def accepts_started(cls, scope_current: bool) -> bool:
        return False

    @classmethod
    def dispatch_bind(cls, owner: ProjectionAttachment, session_id: AcpSessionId, value: CursorEnvelope | QueueChangedUpdate | None) -> None:
        owner._bind_live(session_id, value)

    @classmethod
    def dispatch_callback(cls, owner: ProjectionAttachment, value: CursorEnvelope | QueueChangedUpdate | None, session_id: AcpSessionId) -> None:
        owner._callback_live(value, session_id)

    @classmethod
    def quarantine(cls) -> type[Trust]:
        return cls

    @classmethod
    def doubt(cls) -> type[Trust]:
        return EvidenceLost

    @classmethod
    def retry(cls) -> type[Trust]:
        """A newly initiated request."""
        return cls


class Trusted(Trust):
    settled_state = AvailableAttachment

    @classmethod
    def accepts_callback(cls, pending: bool) -> bool:
        return True

    @classmethod
    def accepts_started(cls, scope_current: bool) -> bool:
        return scope_current

    @classmethod
    def quarantine(cls) -> type[Trust]:
        return EvidenceLost






class EvidenceLost(Trust):
    """A discarded generation floor that no later result can prove superseded; only a fresh
    Agent recovers."""

    @classmethod
    def prepare_retry(cls, buffer: list) -> None:
        buffer.clear()

    @classmethod
    def rejects_bind(cls, newer_than_floor: bool) -> bool:
        return True

    @classmethod
    def dispatch_bind(cls, owner: ProjectionAttachment, session_id: AcpSessionId, value: CursorEnvelope | QueueChangedUpdate | None) -> None:
        pass

    @classmethod
    def dispatch_callback(cls, owner: ProjectionAttachment, value: CursorEnvelope | QueueChangedUpdate | None, session_id: AcpSessionId) -> None:
        pass

    @classmethod
    def doubt(cls) -> type[Trust]:
        return cls


class ProjectionAttachment:
    """One attachment buffers at most 32 updates before binding; no I/O or input effects.

    begin() must run when a trusted new/load request is *initiated*, not when
    its result arrives. The returned token fences overlapping/delayed results.
    """

    MAX_PREBIND = 32

    def __init__(self) -> None:
        self.current: CursorEnvelope | QueueChangedUpdate | None = None
        self.trust: type[Trust] = Trusted
        self.floor: CursorScope | QueueScope | None = None
        self._buffer: list[tuple[AcpSessionId, CursorEnvelope | QueueChangedUpdate]] = []
        # Keep invalidating scopes after their status updates are discarded.
        # In particular begin() after uncertainty must not erase a newer generation
        # merely because an older in-flight result has not arrived yet.
        self._prebind_floors: dict[
            tuple[tuple[str, ...], int | float], CursorScope | QueueScope
        ] = {}
        self._pending = True
        self._token = 0
        self._session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId()

    @property
    def state(self) -> type[AttachmentState]:
        if self._pending:
            return PendingAttachment
        return self.trust.settled_state

    def begin(self, session_id: AcpSessionId | NoAcpSessionId) -> int:
        self._token += 1
        self._session_id = session_id
        self._pending = True
        # Only a newly initiated explicit request can retire ambiguity/overflow.
        self.trust.prepare_retry(self._buffer)
        self.trust = self.trust.retry()
        return self._token

    def is_current_request(self, token: int) -> bool:
        """Fence Agent session/metadata mutation as well as reducer binding."""
        return token == self._token

    def invalidate(self) -> None:
        self.trust = self.trust.doubt()
        self._pending = False
        self._token += 1

    def _observe_floor(self, scope: CursorScope | QueueScope) -> None:
        old = self.floor
        if old is None:
            self.floor = scope
            return
        relation = old.relation(scope)
        if relation.foreign or relation.ambiguous or relation.newer:
            self.floor = scope

    def bind(
        self,
        value: CursorEnvelope | QueueChangedUpdate | None,
        session_id: AcpSessionId,
        token: int,
    ) -> None:
        if token != self._token:
            return
        self.trust.dispatch_bind(self, session_id, value)

    def _bind_live(
        self,
        session_id: AcpSessionId,
        value: CursorEnvelope | QueueChangedUpdate | None,
    ) -> None:
        self._pending = False
        self._session_id = session_id
        envelope = value
        if envelope is None or not envelope.scope.matches_session(session_id):
            self.trust = self.trust.doubt()
            return
        scope = envelope.scope
        observed = self._prebind_floors.get((scope.logical_key, scope.owner_created_at))
        if observed is not None:
            self._observe_floor(observed)
        matching = []
        for receiving_session, buffered in self._buffer:
            other = buffered.scope
            if receiving_session != session_id or scope.relation(other).foreign:
                continue
            if scope.relation(other).ambiguous:
                self.trust = self.trust.doubt()
            elif scope.relation(other).newer:
                self._observe_floor(other)
            elif scope.relation(other).current:
                matching.append(buffered)
        floor = self.floor
        if self.trust.rejects_bind(floor is not None and scope.relation(floor).newer):
            self.trust = self.trust.quarantine()
            return
        if self._conflicts_with_current(scope, envelope):
            self.trust = self.trust.doubt()
            return
        self.current = envelope
        self.trust = Trusted
        self._observe_floor(scope)
        self._buffer.clear()
        self._prebind_floors.clear()
        for buffered in sorted(matching, key=lambda item: item.revision):
            self._apply(buffered)

    def _conflicts_with_current(
        self, scope: CursorScope | QueueScope, envelope: CursorEnvelope | QueueChangedUpdate
    ) -> bool:
        if self.current is None or not self.current.scope.relation(scope).current:
            return False
        return envelope.revision < self.current.revision or (
            envelope.revision == self.current.revision and envelope.digest != self.current.digest
        )

    def callback(
        self, value: CursorEnvelope | QueueChangedUpdate | None, session_id: AcpSessionId
    ) -> None:
        if not self._session_id.accepts(session_id):
            return
        self.trust.dispatch_callback(self, value, session_id)

    def _callback_live(
        self, value: CursorEnvelope | QueueChangedUpdate | None, session_id: AcpSessionId
    ) -> None:
        if not self.trust.accepts_callback(self._pending):
            return
        envelope = value
        if envelope is None:
            self.trust = self.trust.doubt()
            return
        if envelope.scope.foreign_session(session_id):
            return
        if not envelope.scope.matches_session(session_id):
            self.trust = self.trust.doubt()
            return
        if self._pending or self.current is None:
            other = envelope.scope
            if self.current is not None:
                incumbent = self.current.scope
                if incumbent.relation(other).same_incarnation:
                    self._observe_floor(other)
            key = (other.logical_key, other.owner_created_at)
            previous = self._prebind_floors.get(key)
            if previous is not None:
                if previous.relation(other).newer:
                    self._prebind_floors[key] = other
            elif len(self._prebind_floors) < self.MAX_PREBIND:
                self._prebind_floors[key] = other
            else:
                self.trust = EvidenceLost
                return
            if len(self._buffer) == self.MAX_PREBIND:
                self.trust = self.trust.doubt()
                return
            self._buffer.append((session_id, envelope))
            return
        scope, other = (self.current.scope, envelope.scope)
        if scope.relation(other).foreign:
            return
        if scope.relation(other).ambiguous:
            self.trust = self.trust.doubt()
            return
        if scope.relation(other).newer:
            self._observe_floor(other)
            self.trust = self.trust.quarantine()
            return
        if scope.relation(other).older:
            return
        self._apply(envelope)

    def _apply(self, envelope: CursorEnvelope | QueueChangedUpdate) -> None:
        """Only a newer revision replaces the current value; an equal one is a duplicate or a
        conflict, and neither moves it."""
        if envelope.revision > self.current.revision:
            self.current = envelope


class CursorAttachment(ProjectionAttachment):
    """Cursor attachment lifecycle projected as named presentation states."""

    def __init__(self) -> None:
        super().__init__()
        self.sequence = 0

    def advance(self) -> int:
        self.sequence += 1
        return self.sequence

    @property
    def status(self) -> type[CursorStatus]:
        return self.state.project(
            self.current,
            available=lambda current: CursorStatus.external(current.status),
            pending=PendingCursorStatus,
            unavailable=UnavailableCursorStatus,
        )
