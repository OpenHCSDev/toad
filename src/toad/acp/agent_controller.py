"""ACP operations remain owned by the controller after their view retires."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Coroutine
from functools import partial
from pathlib import Path

from acp import schema as protocol
from acp.exceptions import RequestError
from agent_comms.execution.acp_extension import (
    ClearQueueRequest,
    CommsRequest,
    CompactRequest,
    InputFailedUpdate,
    PromptRequest,
    QueuePromptRequest,
    QueueScope,
    SendNowRequest,
    TranscriptSnapshotUpdate,
    encode_request,
)
from agent_comms.execution.acp_failure import ACPFailure, RequestFailure
from agent_comms.execution.shell_command import Command
from agent_comms.nominal.field_codec import NoAcpSessionId

from toad.agent_binding import CompactsContext
from toad.acp.client_session import ClientRequestOwner, ClientSessionRequest, QueueSessionRequest
from toad.acp.queue_attachment import QueueActionRefused
from toad.acp.session_binding import SessionBinding
from toad.acp.status import StopReason
from toad.acp.terminal_controller import TerminalController, TerminalSessionRetired
from toad.terminal_execution import SurfaceAttacher
from toad.client.transcript_reader import CoordinationTranscriptReader
from toad.core import events as core_events
from toad.core.events import (
    AgentFail,
    AvailableCommandsUpdate,
    LogAgentFail,
    McpClientStopped,
    Plan,
)
from toad.plan import PlanDisplayState, PlanItem
from toad.render_backend import Renderer, RenderTask
from toad.surface_binding import DetachedSurfaceBinding, SurfaceBinding
import base64
import mimetypes
from dataclasses import dataclass
from acp import schema
from acp.helpers import ContentBlock
from agent_comms.execution.image_input import MAX_IMAGE_BYTES, ImageInput
from agent_comms.execution.image_inputs import prompt_images
from python_introspect.nominal.field_codec import FieldCodec
from toad.clipboard_image import attachment_directory
from toad.file_kind import FileKind
from toad.prompt.extract import extract_paths_from_prompt


@dataclass
class Resource(ABC):
    """A project file a prompt names with @, read once; each kind builds its own ACP content."""

    root: Path
    path: Path
    mime_type: str

    @abstractmethod
    def content(self, uri: str) -> dict[str, object]:
        """This file as one ACP prompt content block."""

    def removed_spans(self, start: int, end: int) -> tuple[tuple[int, int], ...]:
        """The spans of the prompt text to drop once this file, referenced at ``start:end``,
        is attached: none, so the @reference stays in the text."""
        return ()

@dataclass
class TextResource(Resource):
    """A file read as text."""

    text: str

    def content(self, uri: str) -> dict[str, object]:
        return {"type": "resource", "resource": {"uri": uri, "text": self.text, "mimeType": self.mime_type}}

@dataclass
class BinaryResource(Resource):
    """A file sent as its bytes, such as a compressed one."""

    data: bytes

    def content(self, uri: str) -> dict[str, object]:
        blob = base64.b64encode(self.data).decode("utf-8")
        return {"type": "resource", "resource": {"uri": uri, "blob": blob, "mimeType": self.mime_type}}

@dataclass
class ImageResource(BinaryResource):
    """An image, attached as an image input; its @reference stays in the composer and history
    but leaves the ACP text, so it is not mistaken for @peer routing."""

    def removed_spans(self, start: int, end: int) -> tuple[tuple[int, int], ...]:
        return ((start, end),)

    def content(self, uri: str) -> dict[str, object]:
        image = ImageInput(base64.b64encode(self.data).decode("ascii"), self.mime_type)
        return {**FieldCodec.encode_record(image), "uri": uri}

class ResourceError(Exception):
    """An error occurred reading a resource."""

def load_resource(root: Path, path: Path, *, attachment_root: Path | None = None) -> Resource:
    """Load a resource from the project directory.

    Args:
        root: The project root.
        path: Relative path within project.

    Returns:
        A resource.
    """
    root = root.resolve()
    resource_path = (root / path).resolve()

    if not resource_path.is_relative_to(root) and not (
        attachment_root is not None and resource_path.is_relative_to(attachment_root.resolve())
    ):
        raise ResourceError("Resource path is not relative to project root.")

    mime_type, encoding = mimetypes.guess_file_type(resource_path)
    mime_type = FileKind.for_path(resource_path).mime_type or mime_type
    if mime_type is None:
        mime_type = "application/octet-stream"

    try:
        if mime_type.startswith("image/"):
            with resource_path.open("rb") as source:
                data = source.read(MAX_IMAGE_BYTES + 1)
            if len(data) > MAX_IMAGE_BYTES:
                raise ResourceError("Image exceeds the 4 MiB attachment limit.")
            return ImageResource(root, resource_path, mime_type, data)
        if encoding is not None:
            return BinaryResource(root, resource_path, mime_type, resource_path.read_bytes())
        return TextResource(root, resource_path, mime_type, resource_path.read_text(encoding, errors="replace"))
    except FileNotFoundError:
        raise ResourceError(f"File not found {str(path)!r}")
    except Exception as error:
        raise ResourceError(f"Failed to read {str(path)!r}; {error}")

def build(project_path: Path, prompt: str) -> list[ContentBlock]:
    """Build the prompt structure and extract paths with the @ syntax.

    Args:
        project_path: The project root.
        prompt: The prompt text.

    Returns:
        A list of content blocks.
    """
    prompt_content: list[object] = []

    prompt_content.append({"type": "text", "text": prompt})
    image_spans = []
    for path, start, end in extract_paths_from_prompt(prompt):
        if path.endswith("/"):
            continue
        try:
            resource = load_resource(project_path, Path(path), attachment_root=attachment_directory())
        except ResourceError as error:
            FileKind.for_path(Path(path)).on_load_error(error)
            # TODO: How should this be handled?
            continue
        prompt_content.append(resource.content(resource.path.resolve().as_uri()))
        image_spans.extend(resource.removed_spans(start, end))

    # Attachment references remain in the composer/history (including queue
    # restoration), but aren't mistaken for @peer routing in the ACP text.
    for start, end in reversed(image_spans):
        prompt = prompt[:start] + prompt[end:]
    if image_spans:
        prompt_content[0]["text"] = prompt.strip()
    request = schema.PromptRequest.model_validate(
        {"sessionId": "attachments", "prompt": prompt_content}, strict=True
    )
    prompt_images(request)  # Validate the combined image count/size too.
    return request.prompt



class TaskRunner(ABC):
    @abstractmethod
    async def run[Result](self, task: RenderTask[Result]) -> Result: ...


class ThreadTaskRunner(TaskRunner):
    async def run[Result](self, task: RenderTask[Result]) -> Result:
        return await asyncio.to_thread(task.execute)


class ProcessTaskRunner(TaskRunner):
    def __init__(self, processes: Renderer) -> None:
        self.processes = processes

    async def run[Result](self, task: RenderTask[Result]) -> Result:
        return await self.processes.submit(task)


class AgentController(CompactsContext, SurfaceAttacher, ClientRequestOwner):
    """One operational source; the surface is an optional weak projection."""

    def __init__(self, agent, transcripts: CoordinationTranscriptReader) -> None:
        super().__init__(agent)
        self.terminals = TerminalController(self)
        self.surface: SurfaceBinding = DetachedSurfaceBinding()
        self.task_runner: TaskRunner = ThreadTaskRunner()
        self._deferred_submissions: set[asyncio.Task] = set()
        self.prompt_in_flight = 0
        self.transcripts = transcripts
        self.session = SessionBinding(NoAcpSessionId())
        self.commands: list[object] = []
        self.plan_display = PlanDisplayState()

    def start_terminal_presentation(self, target):
        if self.surface.owns(target):
            self.start_operation(self.terminals.attach(self.surface))

    def owns_terminal(self, binding, controller, terminal_id, execution):
        if self.surface is not binding or self.terminals is not controller:
            return False
        return self.terminals.owns_projection(terminal_id, execution)

    def replace_terminal_session(self):
        previous = self.terminals
        self.terminals = TerminalController(self)
        if previous.executions:
            self.start_operation(previous.close())
        self.start_terminal_presentation(self.surface.target)

    async def terminal_create(self, sessionId: str, command: str,
                              _meta: dict | None = None, args: list[str] | None = None,
                              cwd: str | None = None, env: list[protocol.EnvVariable] | None = None,
                              outputByteLimit: int | None = None) -> protocol.CreateTerminalResponse:
        authority = self.session_request(sessionId)
        terminals = self.terminals
        terminal_env = {variable.name: variable.value for variable in env} if env else {}
        try:
            terminal_id = await terminals.create(
                Command.for_argv(command, args or [], env=terminal_env,
                                 cwd=cwd or str(self.agent.project_root_path)),
                outputByteLimit)
        except TerminalSessionRetired as error:
            raise RequestError.invalid_params({'details': str(error)}) from error
        if authority.current and self.terminals is terminals:
            return protocol.CreateTerminalResponse(terminal_id=terminal_id)
        await terminals.retire(terminal_id)
        authority.require()
        raise RequestError.invalid_params({'details': 'ACP terminal owner was replaced during creation'})

    def terminal_kill(self, sessionId: str, terminalId: str, _meta: dict | None = None) -> protocol.KillTerminalResponse:
        self.session_request(sessionId)
        self.terminals.kill(terminalId)
        return protocol.KillTerminalResponse()

    async def terminal_output(self, sessionId: str, terminalId: str, _meta: dict | None = None) -> protocol.TerminalOutputResponse:
        self.session_request(sessionId)
        return self.terminals.output(terminalId).response()

    async def terminal_release(self, sessionId: str, terminalId: str, _meta: dict | None = None) -> protocol.ReleaseTerminalResponse:
        self.session_request(sessionId)
        await self.terminals.release(terminalId)
        return protocol.ReleaseTerminalResponse()

    async def terminal_wait_for_exit(self, sessionId: str, terminalId: str, _meta: dict | None = None) -> protocol.WaitForTerminalExitResponse:
        authority = self.session_request(sessionId)
        terminals = self.terminals
        completion = await terminals.wait(terminalId)
        authority.require()
        if self.terminals is not terminals:
            raise RequestError.invalid_params({'details': 'ACP terminal owner was replaced while awaiting exit'})
        return completion.wait_response()

    def bind_session(self, session_id) -> None:
        if session_id != self.session.session_id:
            self.replace_terminal_session()
            self.agent.permissions.cancel()
            self.agent.tools.reset()
            self.agent.presentation.turns.reset()
            self.session = SessionBinding(session_id)
            self.reset_configuration()

    def attach(self, binding: SurfaceBinding) -> None:
        previous = self.surface.target
        if self.surface.owns(binding.target):
            binding.close()
            return
        self.detach(previous)
        binding.prepare(self)
        self.surface = binding
        self.agent.permissions.present()
        if self.agent.ready:
            self.start_operation(self.restore(self.surface))
        else:
            self.start_terminal_presentation(binding.target)

    def detach(self, target) -> None:
        if self.surface.owns(target):
            self.surface.close()
            self.surface = DetachedSurfaceBinding()
            self.agent.permissions.detach(target)

    async def restore(self, binding: SurfaceBinding) -> None:

        if self.surface is not binding:
            return
        agent = self.agent
        # Retained operational facts are available now. A source read must not
        # hold modes, commands, plan, queue and cursor behind filesystem I/O.
        agent.configuration.publish()
        agent.update_status_line()
        agent.events.publish(AvailableCommandsUpdate())
        if self.plan_display.entries:

            agent.events.publish(Plan(self.plan_display.entries))
        agent._post_queue_view()
        agent._post_private_cursor()
        agent.publish_coordination(agent.session_id)
        binding.schedule_terminal_presentation(self)

    async def publish_transcript_snapshot(
        self, update: TranscriptSnapshotUpdate, binding: SurfaceBinding, session: SessionBinding
    ) -> None:
        await binding.publish_transcript_snapshot(session, update, self)

    def connection_closed(self) -> None:

        agent = self.agent
        agent.session.closed()
        agent.permissions.cancel()
        agent._invalidate_attachment_views()
        agent.presentation.turns.reset()
        agent.events.publish(McpClientStopped())

    def reset_configuration(self) -> None:
        self.agent.configuration.reset()
        self.agent.configuration.publish()

    def publish_plan(self, entries: list[PlanItem]) -> None:
        """Keep the latest typed source value while its optional view is absent.

        `plan_display` captures the per-entry status from the previous publish before
        replacing the entries, so any frontend can ask `plan_display.newly_complete(entry)`
        to drive the same completion-transition decision — one owner, both frontends
        agree on which rows just transitioned."""

        self.plan_display.update(entries)
        self.agent.events.publish(Plan(entries))

    def publish_commands(self, commands: list[object]) -> None:

        self.commands = commands
        self.agent.events.publish(AvailableCommandsUpdate())

    def start_operation[Result](self, operation: Coroutine[None, None, Result]) -> asyncio.Task[Result]:
        return self.agent.session.start_operation(operation)

    async def operate[Result](self, operation: Coroutine[None, None, Result]) -> Result:
        return await asyncio.shield(self.start_operation(operation))

    async def submit(self, prompt: str, *, request: PromptRequest | None = None):
        agent = self.agent
        command = request if request is not None else QueuePromptRequest(prompt)
        authority = ClientSessionRequest(agent, agent.session_id)
        return await self.operate(
            self._prompt_operation(
                partial(
                    self._submit, prompt, command, authority, agent.queue_attachment.scope, agent.project_root_path
                ),
                authority,
            )
        )

    async def _prompt_operation[Result](
        self, operation: Callable[[], Awaitable[Result]], authority: ClientSessionRequest
    ) -> Result:
        """Keep the request in flight until its operation ends."""
        settle = self.agent.prompt_settlement(authority)
        self.prompt_in_flight += 1
        try:
            return await operation()
        finally:
            self.prompt_in_flight -= 1
            if self.prompt_in_flight == 0 and authority.current:
                settle()

    def accepts_turn_snapshot(self, sequence: int):
        """A remote busy turn does not imply an ordered response on this client."""
        return self.prompt_in_flight == 0 and sequence == self.agent.presentation.turns.sequence

    async def _submit(
        self,
        prompt: str,
        command: PromptRequest,
        authority: ClientSessionRequest,
        queue_scope: QueueScope,
        project: Path,
    ):
        submission = asyncio.current_task() if command.defer_display else None
        if submission is not None:
            self._deferred_submissions.add(submission)
        try:
            command = await self.agent.prepare_command(command, authority, queue_scope)
            content = await asyncio.to_thread(build, project, prompt)
            if any(block.type == "image" for block in content):
                if not self.agent.supports_images:
                    raise ValueError("This agent owner does not support images yet; refresh it while idle.")
            return await self._prompt(content, command, authority, queue_scope)
        finally:
            if submission is not None:
                self._deferred_submissions.discard(submission)

    async def submit_blocks(self, content: list[dict[str, str]], command: CommsRequest):
        agent = self.agent
        authority = QueueSessionRequest(agent, agent.session_id)
        return await self.operate(
            self._prompt_operation(
                partial(self._prompt, content, command, authority, agent.queue_attachment.scope), authority
            )
        )

    async def _prompt(self, content, command, authority: ClientSessionRequest, queue_scope: QueueScope):
        agent = self.agent

        def require():
            authority.require()
            if not agent.queue_attachment.accepts_request(queue_scope):
                raise QueueActionRefused("The queued input owner changed before submission; inspect the current queue.")

        try:
            result = await agent.process.prompt(
                agent, content, encode_request(command), require
            )
        except RequestError as error:
            # The agent answered: this request failed and its session stays open.
            request_failure = RequestFailure.from_error(error)
            report = agent.events.publish
        except OSError as error:
            # The transport is gone, and the session with it.
            request_failure = RequestFailure(ACPFailure.from_detail(None, f"{type(error).__name__}: {error}"), False)
            report = agent.session.record_failure
        else:
            if authority.retired:
                return authority.unconfirmed("the captured ACP session retired before its reply")
            return StopReason.member_named(result.stop_reason)
        if authority.retired:
            return authority.unconfirmed("the captured ACP session retired during the request")
        failure = request_failure.failure
        self._prompt_failed(
            command, authority, queue_scope, failure, report, published=request_failure.notification_published
        )
        return authority.unconfirmed(failure.feedback)

    def _prompt_failed(
        self,
        command,
        authority: ClientSessionRequest,
        queue_scope: QueueScope,
        failure: ACPFailure,
        report: Callable[[AgentFail], None],
        *,
        published: bool = False,
    ) -> None:
        agent = self.agent
        user_text = command.draft_text
        if user_text:
            agent.events.publish(
                core_events.CommsUpdated(
                    InputFailedUpdate(user_text, failure),
                    recover_draft=True,
                    session_id=authority.session_id,
                    queue_scope=queue_scope,
                )
            )
        if not published:
            report(LogAgentFail(failure.title, failure.feedback, log_path=agent.presentation.log_path))

    async def clear_queue(self) -> None:
        await self.submit_blocks([{"type": "text", "text": " "}], ClearQueueRequest())

    async def send_now(self) -> None:
        authority = QueueSessionRequest(self.agent, self.agent.session_id)
        queue_scope = self.agent.queue_attachment.scope
        if pending := tuple(self._deferred_submissions):
            await asyncio.gather(*(asyncio.shield(task) for task in pending))
        await self.operate(
            self._prompt_operation(
                partial(self._prompt, [{"type": "text", "text": " "}], SendNowRequest(), authority, queue_scope),
                authority,
            )
        )

    async def compact_context(self, instructions=None):
        authority = ClientSessionRequest(self.agent, self.agent.session_id)
        return await self.operate(
            self._prompt_operation(partial(self._compact_context, instructions, authority), authority)
        )

    async def _compact_context(self, instructions, authority: ClientSessionRequest):
        agent = self.agent
        try:
            response = await agent.process.prompt(
                agent, [{"type": "text", "text": " "}], encode_request(CompactRequest(instructions)), authority.require
            )
        except RequestError as error:
            failure = RequestFailure.from_error(error).failure
            raise ValueError(
                f"{failure.title}: {failure.detail}\n{failure.input_disposition}\n{failure.action}"
            ) from error
        authority.require()
        if response is None:
            raise ValueError("Compaction returned no result")
        consumer = agent.comms_consumer_class(agent, authority.session_id)
        await consumer.consume_metadata(response.field_meta)
        return consumer.compaction.require()

    async def cancel_prompt(self):
        return await self.operate(self._cancel_prompt(ClientSessionRequest(self.agent, self.agent.session_id)))

    async def _cancel_prompt(self, authority: ClientSessionRequest):
        authority.require()
        try:
            await self.agent.process.rpc.cancel(authority.session_id)
        except RequestError:
            return False
        return authority.current
