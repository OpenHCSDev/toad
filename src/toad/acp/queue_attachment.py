"""Keep queue attachment freshness; queue contents belong to the producer."""

from __future__ import annotations

from dataclasses import dataclass

from agent_comms.execution.acp_extension import (
    IdentifiedInputStarted,
    InputStartedUpdate,
    NoQueueScope,
    PendingQueueProjection,
    QueueChangedUpdate,
    QueueScope,
    UnavailableQueueProjection,
)
from agent_comms.nominal.field_codec import AcpSessionId
from agent_comms.registry.thread_identity import ClaimedIdentity

from agent_comms.transport.attachment_scope import LiveAttachmentScope
from toad.acp.projection_attachment import ProjectionAttachment


class QueueActionRefused(Exception):
    """The captured queue cannot confirm or authorize this action; never replay it."""


class StartedReceipt:
    """Outcome of admitting one identified input-started update."""

    def updates(self) -> tuple[IdentifiedInputStarted, ...]:
        return ()


IGNORED_START = StartedReceipt()


@dataclass(frozen=True)
class AcceptedStart(StartedReceipt):
    """An identified input-started update accepted by this queue attachment."""

    update: IdentifiedInputStarted

    def updates(self) -> tuple[IdentifiedInputStarted, ...]:
        return (self.update,)


class QueueAttachment(ProjectionAttachment):
    def __init__(self):
        super().__init__()
        self._last_started: IdentifiedInputStarted | None = None
        self._pending_starts: list[InputStartedUpdate] = []
        # Core's load answer may name why this attachment cannot take input.
        self.unavailable: UnavailableQueueProjection = UnavailableQueueProjection()

    @property
    def scope(self):
        return self.current.scope if self.current is not None else NoQueueScope()

    @property
    def projection(self):
        return self.state.project(
            self.current,
            available=lambda current: current.projection,
            pending=PendingQueueProjection(),
            unavailable=self.unavailable,
        )

    def accepts_request(self, scope) -> bool:
        """A request's original queue authority must still own this attachment."""
        return self.scope.same_request(scope) and scope.accepts_request(self.projection)

    def _acquire_input_scope(self, scope: QueueScope) -> LiveAttachmentScope:
        if not self.scope.same_request(scope):
            raise ValueError('The original input attachment changed before capture.')
        return scope.require_live()

    def input_identity(self, scope: QueueScope) -> ClaimedIdentity:
        """Authorize only the original captured request through its current observation."""
        return self.projection.input_identity(lambda: self._acquire_input_scope(scope))

    def begin(self, session_id):
        self._pending_starts.clear()
        self.unavailable = UnavailableQueueProjection()
        return super().begin(session_id)

    def bind(self, value: QueueChangedUpdate, session_id: AcpSessionId, token: int):
        result = super().bind(value, session_id, token)
        pending, self._pending_starts = self._pending_starts, []
        starts = tuple(
            item for fact in pending for item in self.started(fact, session_id)
        )
        return result, starts

    def started(
        self, update: InputStartedUpdate, session_id: AcpSessionId
    ) -> tuple[InputStartedUpdate, ...]:
        return update.queue_started(lambda identified: self._identified_started(identified, session_id))

    def _identified_started(
        self, update: IdentifiedInputStarted, session_id: AcpSessionId,
    ) -> tuple[IdentifiedInputStarted, ...]:
        return self._classify_started(update, session_id).updates()

    def _classify_started(
        self, update: IdentifiedInputStarted, session_id: AcpSessionId,
    ) -> StartedReceipt:
        if not update.scope.matches_session(session_id):
            return IGNORED_START
        if self._pending:
            self._observe_floor(update.scope)
            if len(self._pending_starts) >= self.MAX_PREBIND:
                self._quarantine(uncertain=True)
            else:
                self._pending_starts.append(update)
            return IGNORED_START
        if self.quarantined or not self.scope.current_for(update.scope):
            return IGNORED_START
        previous = self._last_started
        if (
            update.text is None
            or update.revision is None
            or (previous is not None and previous.scope.current_for(update.scope)
                and update.revision <= previous.revision)
        ):
            return IGNORED_START
        self._last_started = update
        return AcceptedStart(update)
