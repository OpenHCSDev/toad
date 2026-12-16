"""Where a conversation view's input and queue go, decided once for every frontend.

`SessionSources` answers for a view whose input is a prompt to its agent; `MailboxSources`
for a CLI thread, whose input is a message to Core's inbox, queued like a prompt.
`SourcedConversation` is what both views inherit to read them: their `queue_source` and
where a submission begins. Textual adds its prompt widgets and agent start on subclasses
in `toad.session_presentation`; Qt uses these directly.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable
from functools import partial

from agent_comms.messaging.message_reference import MessageReference
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.registry.thread_presentation import EnsuringSessionLoadPlan

from metaclass_registry.declared_family import DeclaredFamily
from toad.agent_binding import NoAgentConnection
from toad.shell_slot import NoShell, ShellSlot
from toad.core import events as core_events
from toad.client.connection import Observing
from toad.client.goal_source import CommsGoalSource
from toad.client.input_decision import InputAccepted, InputDecision
from toad.client.session_scope import SessionScope
from toad.goal_controls import GoalSource
from toad.submission_queue import BusQueueSource, DetailLines, QueueEvidence, QueueScope, QueueSource
from toad.client.line_blocks import MutedRole, Span
from toad.transcript_publication import CanonicalSourcePublication
from toad.transcript_scope import MailboxSent, TranscriptView


class AgentFactory(
    DeclaredFamily,
    affix="AgentFactory",
    discovery_package="toad.acp.agent",
):
    """ACP agent constructor discovered only when spawning a local ACP agent."""

    @classmethod
    def active(cls) -> type[AgentFactory]:
        factory, = cls.members_with(cls)
        return factory

    @classmethod
    @abstractmethod
    def create(cls, project_root, agent_def, session_id, session_pk, *, app_events, transcripts): ...


class SessionSources(QueueSource):
    """An operational view: its input is a prompt for its agent."""

    def __init__(self) -> None:
        self.agent_binding = NoAgentConnection()
        self.shell: ShellSlot = NoShell()
        self.load_plan = EnsuringSessionLoadPlan()

    def status_row(self, conversation):
        row = self.activity_row(conversation).with_delivery(conversation.input_delivery)
        return conversation.agent_binding.session_disposition.present(row, row.disconnected)

    def activity_row(self, conversation):
        # A Core history source owns status even when its ACP load fails.
        if conversation.transcript.readable:
            return conversation.thread_activity.row
        return conversation.turns.binding.status_row(conversation.thread_activity.row)

    def agent_info(self, conversation) -> str:
        return "shell"

    def prompt(self, conversation):
        raise NotImplementedError(f"{type(self).__name__} provides no Textual prompt widget")

    def queue_summary(self, evidence: QueueEvidence) -> str:
        presentation = evidence.presentation
        projection = presentation.queue
        feedback = projection.feedback(presentation.queue_supported)
        parts = [feedback] if feedback else []
        parts.extend(evidence.submitting.summary)
        for label, texts, detail in (
            ("Queued", tuple(row.preview for row in projection.items), ""),
            ("Restored", tuple(row.preview for row in projection.restored), ", read-only"),
        ):
            if texts:
                parts.append(f"{label} ({len(texts)}{detail}): " + " · ".join(texts[:self.preview_limit]))
        return " | ".join(parts)

    def held_count(self, evidence: QueueEvidence) -> int:
        """Also the prompts the agent accepted and has not taken, and those restored to it."""
        projection = evidence.presentation.queue
        return super().held_count(evidence) + len(projection.items) + len(projection.restored)

    def queue_details(self, evidence: QueueEvidence) -> DetailLines:
        projection = evidence.presentation.queue
        lines: list[tuple[Span, ...]] = [(Span("Submitting is local intent; Queued is producer acceptance, not consumption.", MutedRole),)]
        lines.extend(evidence.submitting.details)
        lines.extend((Span(f"Queued {row.input_id}: {row.preview}", MutedRole),) for row in projection.items)
        lines.extend((Span(f"Restored {row.input_id} (read-only): {row.preview}", MutedRole),)
                     for row in projection.restored)
        lines.append((Span(evidence.presentation.queue_identity, MutedRole),))
        return tuple(lines)

    def queue_scope(self, evidence: QueueEvidence) -> QueueScope:
        return evidence.presentation.queue_scope

    def queue_actions_available(self, evidence: QueueEvidence) -> bool:
        return evidence.presentation.queue_actions_available

    def holds_input(self, evidence: QueueEvidence) -> bool:
        """A running turn takes Enter into the agent's queue."""
        return evidence.busy and evidence.presentation.queue_supported

    async def queue_send_now(self, evidence: QueueEvidence, scope: QueueScope) -> None:
        """Send the agent's queued prompts now; with nothing queued there is nothing to send."""
        if not evidence.presentation.queue.items:
            return
        evidence.presentation.require_queue_action(scope)
        await evidence.presentation.agent.controller.send_now()

    async def queue_clear(self, evidence: QueueEvidence, scope: QueueScope) -> None:
        evidence.presentation.require_queue_action(scope)
        await evidence.presentation.agent.controller.clear_queue()

    def session_settings_entries(self, contents, view) -> tuple:
        """An operational view's agent advertises its settings through ACP."""
        return (contents.session_settings_entry(view),)

    def thread_presented(self, conversation) -> None:
        """A native agent reports its configuration through ACP."""

    def external_transcript_changed(self, conversation) -> None:
        """Core publishes native and CLI drafts through the same transcript store."""
        conversation.transcript.source_requests.request(CanonicalSourcePublication)

    def begin_submission(self, owner, submission):
        """An operational view's input is a prompt for its agent."""
        return owner.view.agent_binding.begin_submission(owner, submission)

    def input_decision(self, conversation) -> InputDecision:
        agent = conversation.agent_binding
        return agent.readiness_decision.then(
            lambda: agent.configuration.model.input_decision
        ).then(
            lambda: conversation.thread_scope.owner_decision(conversation.thread_presentation)
        )

    def start_agent(self, conversation) -> None:
        conversation.agent_binding.start_agent(self, conversation)

    def create_agent(self, conversation) -> None:
        """The unbound view starts a new operational agent for its launch, where this
        platform runs agent processes; where it does not, the view opens without one and
        says why."""
        conversation.app.agent_processes.start(
            partial(self.spawn_agent, conversation),
            partial(self.agent_refused, conversation))

    def agent_refused(self, conversation, reason: str) -> None:
        conversation.feedback.flash(reason)
        conversation.present_without_agent()

    def spawn_agent(self, conversation) -> None:
        """The launch's agent, resuming the view's session when it names one, borrowing the
        processes other sessions already run."""
        app = conversation.app
        agent = AgentFactory.active().create(
            conversation.project_path.path,
            conversation.launch.require_agent(),
            conversation._agent_session_id,
            conversation._session_pk,
            app_events=app.events,
            transcripts=app.coordination_access.transcripts,
        )
        agent.session.load_plan = self.load_plan
        conversation._native_agent_started_here = True
        conversation.bind_agent(agent)
        agent.controller.start_operation(agent.start(app.session_navigation.processes))
        conversation.publish_core(core_events.SessionSubtitleChanged(conversation.agent_title))

    def goal_source(self, conversation) -> GoalSource:
        """An operational view's goal is its agent's."""
        return conversation.agent_binding


class MailboxSources(MailboxSent, BusQueueSource, SessionSources):
    """A CLI thread receives user messages through Core's inbox, not ACP."""

    def __init__(self) -> None:
        super().__init__()
        self.goal_sources: dict[ThreadIncarnation, CommsGoalSource] = {}

    def session_settings_entries(self, contents, view) -> tuple:
        """A CLI's inbox has no ACP session to advertise settings."""
        return ()

    def goal_source(self, conversation) -> GoalSource:
        """A CLI has no agent connection: its goal is the one the bus holds for its inbox, read
        and changed through Core as Qt's goal bar reads it (`CommsGoalSource`). One source per
        incarnation, so a press settles against the source it started on."""
        owner = conversation.goal_owner()
        if owner is None:
            return super().goal_source(conversation)
        return self.goal_sources.setdefault(
            owner, CommsGoalSource(conversation.app, owner, conversation.coordination_root))

    def capture_queue_observing(
        self, transcript: Callable[[Callable[[], Observing]], Observing],
        observing: Callable[[], Observing],
    ) -> Callable[[], Observing]:
        return partial(transcript, super().capture_queue_observing(transcript, observing))

    def activity_row(self, conversation):
        return conversation.thread_activity.row

    def agent_info(self, conversation) -> str:
        return conversation.thread_activity.row.presentation.title

    def begin_submission(self, owner, submission):
        """A CLI thread's input is a message to its inbox, queued like a prompt."""
        view = owner.view
        return view.thread_scope.begin_mailbox(owner, submission, view, self)

    def input_decision(self, conversation) -> InputDecision:
        """A message to the inbox needs no agent on this tab: `begin_mailbox` refuses the send
        it cannot make. Inherited from the session sources, this answered "No agent is
        connected to this tab" for every mailbox."""
        return InputAccepted()

    async def mailbox_sent(self, view: TranscriptView, sent: MessageReference) -> None:
        """Follow the transcript's end; the inbox message shows once the thread records it."""
        view.follow_latest()
        view.external_transcript_changed()


class SourcedConversation:
    """A conversation view reads its queue and starts its submissions through its sources."""

    operational_sources: SessionSources

    @property
    def queue_source(self) -> QueueSource:
        return self.operational_sources

    def begin_submission(self, owner, submission):
        """Where this view's input goes: its operational sources answer for agent and CLI views."""
        return self.operational_sources.begin_submission(owner, submission)

    def external_transcript_changed(self) -> None:
        """Core published this thread's CLI drafts or finished items: its sources read them,
        shown or parked. Both toolkits route `ExternalTranscriptChanged` here; a view that
        waited for a status change instead held a CLI's newest item until its next one."""
        self.operational_sources.external_transcript_changed(self)

    def reload(self) -> None:
        """Read the conversation source when any revision it depends on advances.

        A bus delivery and an external/native transcript append are different revision
        sources for the same conversation.  The window deliberately reports both through
        its page ``reload`` boundary; deriving that boundary from the conversation's one
        source refresh keeps restore, selection, sends and later deliveries on the same
        publication path.
        """
        self.external_transcript_changed()


class BoundSources(SessionScope):
    """A view thread navigation binds: it holds the sources its conversation reads its queue
    and starts its submissions through, and the navigation's bind changes them. Both hooks
    are decided here, once. A frontend says only where the sources are kept
    (`operational_sources`: Textual's screen keeps them on its presentation, Qt's view on
    itself)."""

    operational_sources: object

    def session_settings_entries(self, contents) -> tuple:
        return self.operational_sources.session_settings_entries(contents, self)

    def mailbox_sources(self):
        """The sources of a thread whose input goes to Core's inbox. A frontend whose
        mailbox adds to them (Textual's, its prompt) answers its own."""
        return MailboxSources()

    def apply_external_mailbox_sources(self) -> None:
        """The opened thread takes its input through Core's inbox, not an agent session."""
        self.operational_sources = self.mailbox_sources()

    def apply_native_load_plan(self, plan) -> None:
        """The opened thread's session resumes from `plan`."""
        self.operational_sources.load_plan = plan
