from __future__ import annotations

from abc import abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING

from agent_comms.registry.thread_presentation import ThreadPresentation

from toad.acp.agent_configuration import AgentConfiguration
from toad.acp.status import StopReason
from toad.agent_binding import AgentConnection
from toad.agent_presentation import LocalAgentPresentation
from toad.client.db import DB
from toad.conversation_turn import NoTurn, TurnOwner
from toad.core.events import SessionAgentAttached
from toad.core.link_context_changed import CoreEventStream
from toad.session_observation import SessionObservation
from toad.submission_queue import QueueSource
from toad.surface_binding import SurfaceBinding

if TYPE_CHECKING:
    from agent_comms.registry.thread_presentation import ExistingSessionLoadPlan

    from toad.screens.main import MainScreen
    from toad.widgets.conversation import Conversation, ConversationSessionBinding


class AgentBase(AgentConnection):
    """Base class for an 'agent'."""

    def __init__(self, project_root: Path) -> None:
        self.project_root_path = project_root
        self.events = CoreEventStream(self)
        self.presentation = LocalAgentPresentation(self)

        self.configuration = AgentConfiguration(self)

    def attach_view(self, view) -> None:

        self.attach_surface(view.agent_surface(self.events))
        view.publish_core(SessionAgentAttached())

    def matches_agent(self, agent) -> bool:
        return self is agent

    def cancel_allowed(self, turn: TurnOwner):
        return turn.can_cancel

    def matches_session(self, session_id):
        return self.session_id == session_id

    def borrowed_processes(self):
        return (self.process,)

    async def reconnect_session(
        self, source: MainScreen, plan: ExistingSessionLoadPlan
    ) -> None:
        await self.session.reconnect(plan)

    async def change_project(self, view: Conversation, path: Path) -> None:
        project = await self.update_project(str(path))
        view.flash_success(f"Project changed to {project}")

    def request_compaction(self, view: Conversation, instructions) -> None:
        view.compact_context(instructions)

    def begin_submission(self, owner, submission):
        return owner.start(submission, self)

    def accepts_failed_input(self, message):
        if message.publisher is not self or message.event.session_id != self.session_id:
            return False
        return (
            self.queue_attachment.accepts_request(message.event.queue_scope)
            if message.event.recover_draft
            else True
        )

    def invalidate_observation(self, observation: SessionObservation) -> None:
        observation.schedule(self)

    async def project_changed(self, path: Path) -> None:

        self.project_root_path = path
        if (session_pk := self.session.pk) is not None:
            await DB().session_update_project(session_pk, path)

    def status_text(self):
        """The thread's status line: an agent with no thread shows its context use."""
        return self.context_measurement.status()

    def refresh_context(self, view: Conversation) -> None:
        view.thread_status = self.status_text()

    async def compact_context(self, instructions) -> None:
        await self.controller.compact_context(instructions)

    async def cancel_turn(self, view: Conversation) -> None:
        await view.cancel_bound_turn(self)

    def accepts_message(self, message) -> bool:
        return message.publisher is self and message.event.session_id == self.session_id

    def refresh_projection(self, view: ConversationSessionBinding) -> None:
        view.thread_status = self.status_text()
        view.turns.bound()
        view.submissions.publish_pending()
        view.delivery_observation.invalidate()

    def start_session(self, view: ConversationSessionBinding) -> None:
        if self.ready:
            view.session_ready()

    def start_agent(
        self, sources: QueueSource, view: Conversation
    ) -> None:
        """A connected agent is not created a second time."""

    def update_view(self, view: ConversationSessionBinding) -> None:
        view.apply_bound_agent(self)

    def connected(self, view: ConversationSessionBinding) -> None:
        view.agent_connected(self)

    @property
    def session_disposition(self):
        return self.session.disposition

    @property
    def current_turn(self):
        return NoTurn()

    def attach_surface(self, binding: SurfaceBinding) -> None:
        binding.close()

    async def retire_surface(self, surface: Conversation) -> None:
        await self.stop()

    def observed_thread(self) -> tuple[str, str] | None:
        """The (wire root, thread name) whose status this agent shows; none without coordination."""
        return None

    @abstractmethod
    async def send_prompt(self, prompt: str) -> type[StopReason]:
        """Send a prompt; return its stop reason."""

    @property
    def available_modes(self):
        return ()

    @property
    def current_mode(self):
        return None

    async def set_mode(self, mode_id: str) -> str | None:
        return "This agent does not support mode selection"

    async def set_model(self, model_id: str) -> str | None:
        return "This agent does not support model selection"
