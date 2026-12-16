"""Decode the specification once; typed SDK models own ACP values thereafter."""
from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass

from acp.schema import AgentPlanUpdate, SessionNotification, ToolCall
from agent_comms.execution.acp_extension import AgentCommsUpdate, decode_updates

from metaclass_registry.declared_family import DeclaredFamily
from metaclass_registry.mro_dispatch import MroDispatch, handles
from toad.acp.status import ToolCallStatus
from toad.core.events import ToolCallWireBackend
from toad.render_backend import RenderTask


class NotificationItems(MroDispatch):
    def __init__(self, raw):
        self.raw = raw

    @handles(AgentPlanUpdate)
    def plan(self, notification: AgentPlanUpdate) -> None:
        self.require_plan_items(notification.entries, **self.raw)

    @staticmethod
    def require_plan_items(parsed, entries, **_extensions):
        # The official SDK deliberately drops invalid items. A complete plan
        # replacement may never silently turn invalid required fields into a clear.
        if len(parsed) != len(entries):
            raise ValueError('ACP plan contains invalid entries; the saved plan was not replaced')


class AcpToolCallWireBackend(ToolCallWireBackend):
    """ACP SDK codec backing `ToolCallWire`, discovered only when ACP events cross a wire."""

    @classmethod
    def encode(cls, value: ToolCallStatus) -> object:
        return value.call.model_dump(mode="json", by_alias=True)

    @classmethod
    def decode(cls, value: object) -> ToolCallStatus:
        return ToolCallStatus.from_acp(ToolCall.model_validate(value, strict=True))

    @classmethod
    def schema(cls) -> dict:
        return ToolCall.model_json_schema(by_alias=True)


class SessionUpdateValidation(DeclaredFamily, affix='SessionUpdateValidation'):
    @abstractmethod
    def publish(self, owner, session_id, raw, metadata): ...


@dataclass(frozen=True)
class AcceptedSessionUpdateValidation(SessionUpdateValidation):
    notification: SessionNotification
    updates: tuple[AgentCommsUpdate, ...]

    def publish(self, owner, session_id, raw, metadata) -> None:
        owner.publish(session_id, self.notification, self.updates)


@dataclass(frozen=True)
class RejectedSessionUpdateValidation(SessionUpdateValidation):
    error: str

    def publish(self, owner, session_id, raw, metadata) -> None:
        owner.reject(session_id, raw, metadata, self.error)


@dataclass(frozen=True)
class ValidateSessionUpdateTask(RenderTask[SessionUpdateValidation]):
    """Check complete plans and decode Comms metadata after SDK protocol decoding."""

    notification: SessionNotification
    raw_update: dict

    def execute(self) -> SessionUpdateValidation:
        try:
            NotificationItems(self.raw_update).dispatch_sync(self.notification.update)
            updates = decode_updates(self.notification.update.field_meta)
        except (ValueError, TypeError) as error:
            return RejectedSessionUpdateValidation(str(error))
        return AcceptedSessionUpdateValidation(self.notification, updates)


@dataclass(frozen=True)
class DecodeCommsMetadataTask(RenderTask[tuple[AgentCommsUpdate, ...]]):
    """Request metadata uses the same strict Comms ingress in owned workers."""

    metadata: object

    def execute(self) -> tuple[AgentCommsUpdate, ...]:
        return decode_updates(self.metadata)
