"""Specification-spelled reasons and statuses own toolkit independent facts."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from agent_comms.acp_tool_action import AcpToolAction
from agent_comms.nominal.declared_family import DeclaredFamily
from agent_comms.transcript.transcript_events import (
    ToolEndTranscript,
    ToolStartTranscript,
    ToolTranscript,
)
from metaclass_registry.mro_dispatch import MroDispatch, handles

from toad.client.line_blocks import (
    FailureRole,
    Span,
    SuccessRole,
    Summary,
    ToolArgumentRole,
    ToolVerbRole,
    WorkingRole,
)


@dataclass
class RecordedToolCall:
    """Recorded transcript tool-call carrier, avoiding ACP Pydantic schema import on Comms views."""

    tool_call_id: str
    title: str
    kind: str | None = None
    status: str | None = "completed"
    raw_input: object = None
    content: tuple[object, ...] = ()
    locations: tuple[object, ...] = ()


class StopReason(DeclaredFamily, affix='StopReason'):
    note = ''

    @classmethod
    def record_usage(cls, record: Callable[[], object]) -> None:
        """Only a completed end-turn stop reason records model usage."""


class EndTurnStopReason(StopReason):
    @classmethod
    def record_usage(cls, record: Callable[[], object]) -> None:
        record()


class MaxTokensStopReason(StopReason):
    note = '## Maximum tokens reached\n\n$AGENT reached the maximum output tokens for this turn.'


class MaxTurnRequestsStopReason(StopReason):
    note = '## Maximum model requests reached\n\n$AGENT has exceeded the maximum number of model requests in a single turn.'


class RefusalStopReason(StopReason):
    note = '## Agent refusal\n\n$AGENT has refused to continue.'


class CancelledStopReason(StopReason):
    pass


class UnreportedStopReason(StopReason, declared_name=None):
    """The turn ended without a reason from the agent: its request failed or its session retired."""


@dataclass(frozen=True)
class ToolCallStatus(MroDispatch, DeclaredFamily, affix='ToolCallStatus'):
    call: object

    @classmethod
    def from_acp(cls, call: object):
        kind = cls.member_named(call.status) if call.status else PendingToolCallStatus
        return kind(call)

    @classmethod
    def from_transcript(cls, events: tuple[ToolTranscript, ...]):
        """Acquire one recorded call before its fragment enters native layout.

        The fragment producer owns grouping and event order. Native consumers
        borrow the final ACP state, including an end without its earlier start.
        """
        first = events[0]
        call = RecordedToolCall(tool_call_id=first.tool_call_id, title=first.title,
                                kind=AcpToolAction.kind(first.kind), status='completed')
        consumer = cls(call)
        for event in events:
            consumer.dispatch_sync(event)
        return cls.from_acp(call)

    @handles(ToolStartTranscript)
    def recorded_start(self, event: ToolStartTranscript):
        self.call.status = 'in_progress'
        self.call.title = event.title
        self.call.kind = AcpToolAction.kind(event.kind)
        self.call.raw_input = event.raw_input

    @handles(ToolEndTranscript)
    def recorded_end(self, event: ToolEndTranscript):
        self.call.status = "completed" if event.ok else "failed"
        # Saved output stays on its already-decoded result, not a JSON/SDK copy.

    def project_output(self, parts, project):
        """Only completed sends may replace reported output with a proved body."""
        return parts

    completed = False
    failed = False
    summary_suffix = ''
    summary_role = WorkingRole

    @property
    def title(self) -> str:
        return self.call.title or 'Tool'

    @property
    def summary(self) -> Summary:
        """The argument may clip; the outcome keeps its space and meaning."""
        verb, separator, argument = self.title.partition(' ')
        return Summary((Span(verb, ToolVerbRole), Span(separator + argument, ToolArgumentRole)),
                       kept=(Span(self.summary_suffix, self.summary_role),))

    @classmethod
    def activity(cls, turns, output, title):
        """Record this tool call status's effect on turn activity and output boundaries."""


class ActiveToolCallStatus(ToolCallStatus, declared_name=None):
    """A queued or running tool call whose title describes active turn work."""

    @classmethod
    def activity(cls, turns, output, title):
        turns.describe(' '.join(title.splitlines()))


class FinishedToolCallStatus(ToolCallStatus, declared_name=None):
    """A completed or failed tool call that marks an output boundary."""

    @classmethod
    def activity(cls, turns, output, title):
        output.boundary()


class PendingToolCallStatus(ActiveToolCallStatus):
    summary_suffix = ' · queued'


class InProgressToolCallStatus(ActiveToolCallStatus):
    summary_suffix = ' · running'


class CompletedToolCallStatus(FinishedToolCallStatus):
    completed = True
    summary_suffix = ' ✔'
    summary_role = SuccessRole

    def project_output(self, parts, project):
        return project(parts)


class FailedToolCallStatus(FinishedToolCallStatus):
    failed = True
    summary_suffix = ' · failed'
    summary_role = FailureRole
