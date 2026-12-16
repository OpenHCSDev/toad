from __future__ import annotations
import asyncio
from dataclasses import dataclass, field, replace
from pathlib import Path

from acp import schema
from acp.exceptions import RequestError
import rich.repr
from acp.schema import ToolCall, ToolCallStart, ToolCallUpdate
from agent_comms.execution.acp_extension import (
    InputStartedUpdate,
    PromptRequest,
)
from agent_comms.execution.context_reading import UnmeasuredContext
from agent_comms.messaging.sent_message import AssignedSourceIdentity
from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId, ToolCallId

from agent_comms.transcript.transcript_wire import NativeCommittedPrefix
from toad import paths
from toad.acp.agent_configuration import (
    ModelConfigurationSetting,
)
from toad.acp.agent_controller import AgentController
from toad.acp.agent_log import AgentLog
from toad.acp.agent_process import AgentProcess
from toad.acp.agent_session import AgentSession
from toad.acp.attachment_presentation import CursorPresentation, QueuePresentation
from toad.acp.client_session import ClientRequestOwner, ClientSessionRequest
from toad.acp.comms_updates import CommsUpdateConsumer
from toad.acp.context_measurement import ContextMeasurement
from toad.acp.permission_controller import PermissionController
from toad.acp.projection_attachment import CursorAttachment
from toad.acp.queue_attachment import QueueAttachment
from toad.acp.session_agent import SessionAgent
from toad.acp.status import ToolCallStatus
from toad.client.session_sources import AgentFactory
from toad.client.transcript_reader import CoordinationTranscriptReader
from toad.agent_presentation import ACPAgentPresentation
from toad.client.agent_schema import AgentDefinition
from toad.commit_claims import CapturedClaim
from toad.core import events, events as core_events
from toad.client.platform import host
from toad.core.events import UpdateStatusLine
from toad.core.link_context_changed import CoreEventStream
from abc import abstractmethod
from acp.schema import (
    AgentMessageChunk,
    AgentPlanUpdate,
    AgentThoughtChunk,
    AvailableCommandsUpdate,
    ConfigOptionUpdate,
    CurrentModeUpdate,
    SessionInfoUpdate,
    SessionNotification,
    TextContentBlock,
    ToolCallProgress,
    UsageUpdate,
    UserMessageChunk,
)
from agent_comms.execution.acp_extension import AgentCommsUpdate
from agent_comms.nominal.field_codec import FieldCodec
from metaclass_registry.mro_dispatch import MroDispatch, handles
from toad.acp.sdk_boundary import ValidateSessionUpdateTask
from toad.live_output import ResponseStream, ThoughtStream
from toad.plan import decode_plan
from toad.project_link import AcpLogLink



class SessionUpdateEffect(MroDispatch):
    """Effect registrations consume official SDK declarations, never raw shapes."""

    def __init__(self, agent, consumer: CommsUpdateConsumer):
        self.agent, self.consumer = agent, consumer

    def require_supported(self, notification: SessionNotification):
        if not any(self.handlers_for(notification.update)):
            raise ValueError(f"ACP update capability is not supported: {type(notification.update).__name__}")

    @handles(UserMessageChunk)
    def user(self, update: UserMessageChunk):
        UserContentEffect(self.agent).dispatch_sync(update.content)

    @handles(AgentMessageChunk)
    def message(self, update: AgentMessageChunk):
        AgentContentEffect(self.agent, self.consumer.response_stream()).dispatch_sync(update.content)

    @handles(AgentThoughtChunk)
    def thought(self, update: AgentThoughtChunk):
        ThoughtContentEffect(self.agent).dispatch_sync(update.content)

    @handles(ToolCallStart)
    def tool_start(self, update: ToolCallStart):
        self.agent.tools.begin(update)

    @handles(ToolCallProgress)
    def tool_progress(self, update: ToolCallProgress):
        self.agent.tools.update(update)

    @handles(AgentPlanUpdate)
    def plan(self, update: AgentPlanUpdate):
        self.agent.controller.publish_plan(decode_plan(update.entries))

    @handles(AvailableCommandsUpdate)
    def commands(self, update: AvailableCommandsUpdate):
        self.agent.controller.publish_commands(update.available_commands)

    @handles(CurrentModeUpdate)
    def mode(self, update: CurrentModeUpdate):
        self.agent.configuration.receive_current_mode(update.current_mode_id)

    @handles(ConfigOptionUpdate)
    def config(self, update: ConfigOptionUpdate):
        self.agent.configuration.receive(update.config_options)

    @handles(SessionInfoUpdate)
    def info(self, update: SessionInfoUpdate):
        if "title" in update.model_fields_set:
            self.agent.events.publish(events.SessionInfoUpdate(update.title))

    @handles(UsageUpdate)
    def usage(self, update: UsageUpdate):
        self.agent.context_measurement = ContextMeasurement.live(update.used, update.size, update.cost)
        self.agent.update_status_line()

class MessageContentEffect(MroDispatch):
    def __init__(self, agent):
        self.agent = agent

    @handles(TextContentBlock)
    def text(self, content: TextContentBlock):
        if content.text:
            self.publish(content)

    def publish(self, content: TextContentBlock):
        _step_value = self._publish_step(content)
        self.agent.events.publish(_step_value)

    @abstractmethod
    def _publish_step(self, content: TextContentBlock):
        ...

class UserContentEffect(MessageContentEffect):
    def _publish_step(self, content: TextContentBlock):
        return events.UserMessage(content.type, content.text)

class ThoughtContentEffect(MessageContentEffect):
    def _publish_step(self, content: TextContentBlock):
        return (events.Thinking(content.type, content.text,
            ThoughtStream(source_claim=self.agent.controller.session.output.assistant)))

class AgentContentEffect(MessageContentEffect):
    def __init__(self, agent, stream: ResponseStream):
        super().__init__(agent)
        self.stream = stream

    def _publish_step(self, content: TextContentBlock):
        text = content.text
        if text.startswith("[agent error]"):
            text += f"\n\n{AcpLogLink.markdown(self.agent.presentation.log_path)}"
        return events.Update(content.type, text, self.stream)

class SessionNotificationOwner(ClientRequestOwner):
    def __init__(self, agent):
        super().__init__(agent)
        self.lock = asyncio.Lock()

    async def receive(self, notification, raw_update):
        authority = ClientSessionRequest(self.agent, self.agent.session_id)
        session_id = FieldCodec.decode(AcpSessionId, notification.session_id)
        async with self.lock:
            if authority.retired or not authority.binding.accepts_notification(session_id):
                return
            validation = await self.agent.controller.task_runner.run(
                ValidateSessionUpdateTask(notification, raw_update)
            )
            if authority.retired:
                return
            validation.publish(self, session_id, raw_update, notification.field_meta)

    def reject(self, session_id: AcpSessionId, update, metadata, error: str):
        self.agent.log(
            f"[ACP rejected session/update] raw={{'sessionId': {session_id!r}, "
            f"'update': {update!r}, '_meta': {metadata!r}}}; validation={error}"
        )
        self.agent.events.publish(events.RejectedSessionUpdate())

    def publish(self, session_id: AcpSessionId, update: SessionNotification, facts: tuple[AgentCommsUpdate, ...]):
        metadata = update.update.field_meta
        consumer = self.agent.comms_consumer_class(self.agent, session_id)
        effect = SessionUpdateEffect(self.agent, consumer)
        try:
            effect.require_supported(update)
        except (TypeError, ValueError) as error:
            self.reject(session_id, update, metadata, str(error))
            return
        for fact in facts:
            consumer.dispatch_sync(fact)
        effect.dispatch_sync(update.update)

class FileClientRequestOwner(ClientRequestOwner):
    def read_text_file(self, sessionId: str, path: str, line: int | None = None,
                       limit: int | None = None) -> schema.ReadTextFileResponse:
        self.session_request(sessionId)
        read_path = self.agent.project_root_path / path
        try:
            text = read_path.read_text(encoding='utf-8', errors='ignore')
        except IOError:
            text = ''
        if line is not None:
            start = max(0, line - 1)
            end = None if limit is None else start + limit
            text = '\n'.join(text.splitlines()[start:end])
        return schema.ReadTextFileResponse(content=text)

    def write_text_file(self, sessionId: str, path: str, content: str) -> schema.WriteTextFileResponse:
        self.session_request(sessionId)
        write_path = self.agent.project_root_path / path
        write_path.write_text(content, encoding='utf-8', errors='ignore')
        return schema.WriteTextFileResponse()


@dataclass(frozen=True)
class SessionToolCall:
    call: ToolCall
    request: ClientSessionRequest
    scope: AssignedSourceIdentity | None
    source_claim: CapturedClaim = field(default_factory=CapturedClaim, compare=False)

    def update(self, value: ToolCallUpdate):
        changes = {name: getattr(value, name) for name in value.model_fields_set
                   if name in ToolCall.model_fields and getattr(value, name) is not None}
        return replace(self, call=self.call.model_copy(update=changes, deep=True))

    def accepts(self, event, scope):
        return (self.request.current and self.call is event.tool_call.call
                and event.in_native_source(scope))


class SessionToolCalls:
    def __init__(self, agent):
        self.agent = agent
        self.calls: dict[str, SessionToolCall] = {}

    def reset(self):
        self.calls.clear()

    def committed(self, tool_id: ToolCallId, source: NativeCommittedPrefix) -> None:
        if tool_id in self.calls:
            self.calls[tool_id].source_claim.seal(source)

    @property
    def scope(self):
        return self.agent.tool_scope

    def capture(self, call):
        return SessionToolCall(call, ClientSessionRequest(self.agent, self.agent.session_id), self.scope)

    def presentation(self, event):
        current = self.calls.get(event.tool_call.call.tool_call_id)
        return current if current is not None and current.accepts(event, self.scope) else None

    def publish(self, current):
        self.agent.events.publish(events.ToolCall(ToolCallStatus.from_acp(current.call), current.scope))

    def begin(self, value: ToolCallStart):
        # The boundary validated inherited SDK fields already. Keep that SDK
        # snapshot with the exact existing session request, never inside it.
        current = self.capture(ToolCall.model_construct(**{
            name: getattr(value, name) for name in ToolCall.model_fields
        }))
        self.calls[value.tool_call_id] = current
        self.publish(current)

    def merge(self, value: ToolCallUpdate):
        tool_id = value.tool_call_id
        current = self.calls.get(tool_id)
        if current is None or current.request.retired:
            current = self.capture(ToolCall(tool_call_id=tool_id, title='Tool call'))
        current = current.update(value)
        self.calls[tool_id] = current
        return current

    def update(self, value):
        self.publish(self.merge(value))

    def permission(self, value):
        return self.merge(value).call


@rich.repr.auto
class Agent(SessionAgent):
    comms_consumer_class = CommsUpdateConsumer
    prompt_refusals = (RequestError,)

    def capture_request(self) -> ClientSessionRequest:
        return ClientSessionRequest(self, self.session_id)

    @property
    def committed_native_output(self):
        return self.controller.session.output.committed_source

    """An agent that speaks the APC (https://agentclientprotocol.com/overview/introduction) protocol."""

    def __init__(
        self,
        project_root: Path,
        agent: AgentDefinition,
        session_id: AcpSessionId | NoAcpSessionId,
        session_pk: int | None = None,
        *,
        app_events: CoreEventStream,
        transcripts: CoordinationTranscriptReader,
    ) -> None:
        """

        Args:
            project_root: Project root path.
            command: Command to launch agent.
        """
        super().__init__(project_root)
        self.process = AgentProcess(self)
        self.presentation = ACPAgentPresentation(self)
        self.permissions = PermissionController(self)
        self.controller = AgentController(self, transcripts)
        self.tools = SessionToolCalls(self)
        self.definition = agent
        self.controller.bind_session(session_id)
        self.updates = SessionNotificationOwner(self)
        self.files = FileClientRequestOwner(self)
        self.session = AgentSession(self, session_pk, app_events)
        self.done_event = asyncio.Event()
        self._private_cursor = CursorAttachment()
        self.queue_attachment = QueueAttachment()
        log_filename: str = paths.generate_datetime_filename(f"{agent.name}", ".txt")
        if (log_path := AgentLog.selected()) is not None:
            self.presentation.log_path = log_path
        else:
            self.presentation.log_path = paths.get_log() / log_filename
        self.context_measurement = ContextMeasurement.saved(UnmeasuredContext())

    @property
    def command(self) -> str | None:
        """The command used to launch the agent, or `None` if there isn't one."""
        return host.select(self.definition.run_command)

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.project_root_path
        yield self.command

    def log(self, line: str) -> None:
        """Append a line to this agent's log file (written off the UI thread)."""
        AgentLog.shared().append(self.presentation.log_path, line)

    def get_info(self) -> str:
        return self.definition.name

    async def start(self, processes: tuple[AgentProcess, ...] = ()) -> None:
        """Start the operational agent; attachment resources are acquired separately."""
        await self.process.start(self, processes)

    def update_status_line(self) -> None:
        """The measurement owns availability and source-specific presentation."""
        self.events.publish(UpdateStatusLine())

    async def stop(self) -> None:
        """Gracefully stop the process."""
        self.session.close()
        await self.controller.terminals.close()
        await self.session.touch()

        await self.process.stop(self)


    async def send_prompt(self, prompt: str, *, request: PromptRequest | None = None):
        """Submit through AgentBase's contract; the controller runs the request."""
        return await self.controller.submit(prompt, request=request)


    @property
    def session_id(self):
        return self.controller.session.session_id

    @session_id.setter
    def session_id(self, value) -> None:
        self.controller.bind_session(value)

    @property
    def ready(self):
        return self.session.ready

    @property
    def current_turn(self):
        return self.presentation.turns.owner

    async def retire_surface(self, surface) -> None:
        if self.controller.surface.owns(surface):
            self.detach_surface(surface)
            await self.stop()

    def attach_surface(self, surface) -> None:
        self.controller.attach(surface)

    def detach_surface(self, surface) -> None:
        self.controller.detach(surface)

    def _post_queue_view(self, starts: tuple[InputStartedUpdate, ...] = ()) -> None:
        self.controller.surface.sync_queue()
        if starts:
            self.events.publish(core_events.CommsUpdated(QueuePresentation(starts), self.session_id))

    def _post_private_cursor(self) -> None:
        sequence = self._private_cursor.advance()
        self.events.publish(core_events.CommsUpdated(CursorPresentation(self._private_cursor.status), self.session_id, sequence))

    def _invalidate_attachment_views(self) -> None:
        self._private_cursor.invalidate()
        self._post_private_cursor()
        self.queue_attachment.invalidate()
        self._post_queue_view()


    @property
    def available_modes(self):
        return self.configuration.mode.choices

    @property
    def current_mode(self):
        return self.configuration.mode.selected

    async def set_mode(self, mode_id: str) -> str | None:
        return await self.configuration.mode.select(self, mode_id)

    async def set_model(self, model_id: str) -> str | None:
        return await self.configuration.setting(ModelConfigurationSetting).select(self, model_id)

    async def cancel(self) -> bool:
        """AgentBase cancellation contract."""
        return await self.controller.cancel_prompt()

    async def set_session_name(self, name: str) -> None:
        await self.session.set_name(name)


class AcpAgentFactory(AgentFactory):
    """Registered ACP agent constructor discovered by `AgentFactory` on local spawn."""

    @classmethod
    def create(cls, project_root, agent_def, session_id, session_pk, *, app_events, transcripts) -> Agent:
        return Agent(
            project_root,
            agent_def,
            session_id,
            session_pk,
            app_events=app_events,
            transcripts=transcripts,
        )
