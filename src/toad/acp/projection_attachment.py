"""Attachment freshness for already-decoded producer-owned observations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import TypeVar

from agent_comms.execution.acp_extension import (
    CursorEnvelope,
    QueueChangedUpdate,
    QueueScope,
)
from agent_comms.transport.attachment_scope import CursorScope
from toad.private_native_cursor import (
    CursorStatus,
    PendingCursorStatus,
    UnavailableCursorStatus,
)

from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId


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


class ProjectionAttachment:
    """One attachment buffers at most 32 updates before binding; no I/O or input effects.

    begin() must run when a trusted new/load request is *initiated*, not when
    its result arrives. The returned token fences overlapping/delayed results.
    """

    MAX_PREBIND = 32

    def __init__(self) -> None:
        self.current: CursorEnvelope | QueueChangedUpdate | None = None
        self.quarantined = False
        self.floor: CursorScope | QueueScope | None = None
        self._buffer: list[tuple[AcpSessionId, CursorEnvelope | QueueChangedUpdate]] = []
        # Keep invalidating scopes after their status updates are discarded.
        # In particular begin() after uncertainty must not erase a newer generation
        # merely because an older in-flight result has not arrived yet.
        self._prebind_floors: dict[
            tuple[tuple[str, ...], int | float], CursorScope | QueueScope
        ] = {}
        self._uncertain = False
        self._evidence_lost = False
        self._pending = True
        self._token = 0
        self._session_id: AcpSessionId | NoAcpSessionId = NoAcpSessionId()

    @property
    def state(self) -> type[AttachmentState]:
        if self._pending:
            return PendingAttachment
        if self.quarantined or self._uncertain or self._evidence_lost:
            return UnavailableAttachment
        return AvailableAttachment

    def begin(self, session_id: AcpSessionId | NoAcpSessionId) -> int:
        self._token += 1
        self._session_id = session_id
        self._pending = True
        # Only a newly initiated explicit request can retire ambiguity/overflow.
        if self._uncertain:
            self._buffer.clear()
            self._uncertain = False
        return self._token

    def is_current_request(self, token: int) -> bool:
        """Fence Agent session/metadata mutation as well as reducer binding."""
        return token == self._token

    def invalidate(self) -> None:
        self.quarantined = True
        self._uncertain = True
        self._pending = False
        self._token += 1

    def _quarantine(self, *, uncertain: bool = False) -> None:
        self.quarantined = True
        self._uncertain |= uncertain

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
    ) -> str:
        if token != self._token:
            return "reject_old_request"
        if self._evidence_lost:
            self._quarantine()
            return "reject_evidence_lost"
        self._pending = False
        self._session_id = session_id
        envelope = value
        if (
            envelope is None
            or not envelope.scope.matches_session(session_id)
        ):
            self._quarantine(uncertain=True)
            return "reject_unavailable_binding"
        scope = envelope.scope
        observed = self._prebind_floors.get((scope.logical_key, scope.owner_created_at))
        if observed is not None:
            self._observe_floor(observed)
        matching = []
        for receiving_session, buffered in self._buffer:
            other = buffered.scope
            if (
                receiving_session != session_id
                or scope.relation(other).foreign
            ):
                continue
            if scope.relation(other).ambiguous:
                self._uncertain = True
            elif scope.relation(other).newer:
                self._observe_floor(other)
            elif scope.relation(other).current:
                matching.append(buffered)
        floor = self.floor
        if self._uncertain or (
            floor is not None
            and scope.relation(floor).newer
        ):
            self._quarantine()
            return "reject_binding_floor_or_uncertainty"
        if (
            self.current is not None
            and self.current.scope.relation(scope).current
            and (
                envelope.revision < self.current.revision
                or (
                    envelope.revision == self.current.revision
                    and envelope.digest != self.current.digest
                )
            )
        ):
            self._quarantine(uncertain=True)
            return "reject_stale_or_conflicting_binding"
        self.current = envelope
        self.quarantined = False
        self._observe_floor(scope)
        self._buffer.clear()
        self._prebind_floors.clear()
        for buffered in sorted(matching, key=lambda item: item.revision):
            self._apply(buffered)
        return "bind"

    def callback(
        self, value: CursorEnvelope | QueueChangedUpdate | None, session_id: AcpSessionId
    ) -> str:
        if not self._session_id.accepts(session_id):
            return "reject_foreign_session"
        if self._evidence_lost:
            return "reject_evidence_lost"
        if self.quarantined and not self._pending:
            return "reject_quarantined"
        envelope = value
        if envelope is None:
            self._quarantine(uncertain=True)
            return "quarantine_unavailable"
        if envelope.scope.foreign_session(session_id):
            return "reject_foreign_session"
        if not envelope.scope.matches_session(session_id):
            self._quarantine(uncertain=True)
            return "quarantine_unavailable"
        if self._pending or self.current is None:
            other = envelope.scope
            if self.current is not None:
                incumbent = self.current.scope
                if (
                    incumbent.relation(other).same_incarnation
                ):
                    self._observe_floor(other)
            key = other.logical_key, other.owner_created_at
            previous = self._prebind_floors.get(key)
            if previous is not None:
                if previous.relation(other).newer:
                    self._prebind_floors[key] = other
            elif len(self._prebind_floors) < self.MAX_PREBIND:
                self._prebind_floors[key] = other
            else:
                # A distinct identity would lose a generation floor. Unlike update
                # overflow, no later result on this attachment can prove it
                # superseded the discarded observation. Require a fresh Agent.
                self._evidence_lost = True
                self._quarantine(uncertain=True)
                return "quarantine_evidence_lost"
            if len(self._buffer) == self.MAX_PREBIND:
                self._quarantine(uncertain=True)
                return "quarantine_overflow"
            self._buffer.append((session_id, envelope))
            return "buffer"
        scope, other = self.current.scope, envelope.scope
        if scope.relation(other).foreign:
            return "reject_foreign_scope"
        if scope.relation(other).ambiguous:
            self._quarantine(uncertain=True)
            return "quarantine_ambiguous"
        if scope.relation(other).newer:
            self._observe_floor(other)
            self._quarantine()
            return "quarantine_newer_generation"
        if scope.relation(other).older:
            return "reject_stale_scope"
        return self._apply(envelope)

    def _apply(self, envelope: CursorEnvelope | QueueChangedUpdate) -> str:
        if envelope.revision < self.current.revision:
            return "reject_stale_revision"
        if envelope.revision == self.current.revision:
            return (
                "duplicate"
                if envelope.digest == self.current.digest
                else "reject_equal_revision_conflict"
            )
        self.current = envelope
        return "accept"


class CursorAttachment(ProjectionAttachment):
    """Cursor attachment lifecycle projected as named presentation states."""

    @property
    def status(self) -> type[CursorStatus]:
        return self.state.project(
            self.current,
            available=lambda current: CursorStatus.external(current.status),
            pending=PendingCursorStatus,
            unavailable=UnavailableCursorStatus,
        )
