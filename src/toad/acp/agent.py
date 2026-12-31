from __future__ import annotations
import asyncio
import json
import os
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import Optional

import toad
from acp import Client, ClientSideConnection, schema
from acp.connection import StreamDirection, StreamEvent
from acp.exceptions import RequestError
import rich.repr
from acp.schema import ToolCall, ToolCallStart, ToolCallUpdate
from agent_comms.errors import RouteChangedError
from agent_comms.execution.acp_extension import (
    HistoryOnlyQueueProjection,
    InputStartedUpdate,
    PromptRequest,
)
from agent_comms.execution.acp_failure import ACPFailure, RequestFailure
from agent_comms.execution.child_process import (
    AttachedChild,
    StreamingChildStdio,
    join_retirement,
)
from agent_comms.execution.context_reading import UnmeasuredContext
from agent_comms.execution.input_attempt import NotSentInput
from agent_comms.execution.launch_root import LaunchRoot
from agent_comms.execution.owner_protocol import IncompatibleOwner
from agent_comms.installer.route_selection import RouteSelection
from agent_comms.messaging.sent_message import AssignedSourceIdentity
from agent_comms.nominal.field_codec import AcpSessionId, NoAcpSessionId, ToolCallId

from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_presentation import (
    EnsuringSessionLoadPlan,
    FailedSessionLoadPlan,
    SessionLoadPlan,
)
from agent_comms.transcript.transcript_wire import NativeCommittedPrefix
from metaclass_registry.declared_family import DeclaredFamily
from pydantic import JsonValue
from toad import constants, paths
from toad.acp.agent_configuration import (
    ModelConfigurationSetting,
)
from toad.acp.agent_controller import AgentController
from toad.acp.agent_log import AgentLog
from toad.acp.attachment_presentation import CursorPresentation, QueuePresentation
from toad.acp.client_session import ClientRequestOwner, ClientSessionRequest
from toad.acp.comms_updates import CommsUpdateConsumer
from toad.acp.context_measurement import ContextMeasurement
from toad.acp.permission_controller import PermissionController
from toad.acp.projection_attachment import CursorAttachment
from toad.acp.queue_attachment import QueueAttachment
from toad.acp.session_agent import SessionAgent
from toad.acp.status import ToolCallStatus
from toad.client.db import DB, SessionMeta
from toad.client.resource_release import AsyncResourceRelease
from toad.client.session_disposition import (
    ActiveSessionDisposition,
    FailedSessionDisposition,
    HistoryOnlySessionDisposition,
    RefusedSessionDisposition,
    SessionDisposition,
)
from toad.client.session_sources import AgentFactory
from toad.client.transcript_reader import CoordinationTranscriptReader
from toad.agent_presentation import ACPAgentPresentation
from toad.client.agent_schema import AgentDefinition
from toad.commit_claims import CapturedClaim
from toad.core import events, events as core_events
from toad.client.platform import host
from toad.core.events import (
    AgentFail,
    AgentReady,
    LogAgentFail,
    UnsupportedResumeAgentFail,
    UpdateStatusLine,
)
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
from python_introspect.nominal.field_codec import FieldCodec
from metaclass_registry.mro_dispatch import MroDispatch, handles
from toad.acp.sdk_boundary import ValidateSessionUpdateTask
from toad.live_output import ResponseStream, ThoughtStream
from toad.plan import decode_plan
from toad.project_link import AcpLogLink



PROTOCOL_VERSION = 1


class AgentSession:
    """Own readiness and durable session effects; binding identity stays on the controller."""

    reconnect_timeout_seconds = 30

    def __init__(self, agent, pk, app_events: CoreEventStream) -> None:
        self.agent = agent
        # The app's stream: its thread rows show this session's state, attached to a view or not.
        self.app_events = app_events
        self.task = None
        self.responses = set()
        self.retirement = None
        self._disposition: SessionDisposition = ActiveSessionDisposition(self)
        self.pk = pk
        self.chosen_name = None
        self.connected = False
        self.reconnecting = False
        self.load_plan: SessionLoadPlan = EnsuringSessionLoadPlan()
        self.settled = asyncio.Event()

    @property
    def disposition(self) -> SessionDisposition:
        return self._disposition

    @disposition.setter
    def disposition(self, state: SessionDisposition) -> None:
        if state is not self._disposition:
            self._disposition = state
            self.agent.publish_thread_row_state()

    @property
    def capabilities(self):
        response = self.agent.process.initialization
        return (response.agent_capabilities if response is not None
                and response.agent_capabilities is not None else schema.AgentCapabilities())

    @property
    def accepts_updates(self):
        return self.disposition.accepts_updates

    def accepts_session(self, session_id: AcpSessionId | NoAcpSessionId) -> bool:
        """Only this active session may consume work for its current binding."""
        return self.accepts_updates and self.agent.session_id == session_id

    def start_operation(self, operation):
        task = asyncio.create_task(operation)
        if not self.accepts_updates:
            task.cancel()
        self.responses.add(task)
        task.add_done_callback(self.responses.discard)
        return task

    def close(self) -> None:
        self.disposition = self.disposition.close(self.agent)

    def reopen(self) -> None:
        self.disposition = ActiveSessionDisposition(self)
        self.retirement = None

    def start(self) -> None:
        self.task = asyncio.create_task(self.run())
        self.task.add_done_callback(self.session_finished)

    def begin_retirement(self):
        self.close()
        if self.retirement is None:
            self.retirement = asyncio.create_task(self._retire())
            self.retirement.add_done_callback(self.retirement_finished)
        return self.retirement

    async def retire(self) -> None:
        await join_retirement(self.begin_retirement())

    async def _retire(self) -> None:
        pending = tuple(task for task in (self.task, *self.responses)
                        if task is not None)
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self.responses.clear()
        self.task = None
        await self.agent.process.detach(self)

    def session_finished(self, task) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None and self.accepts_updates:
            self.startup_failed(f"{type(error).__name__}: {error}")

    def retirement_finished(self, task) -> None:
        if task.cancelled():
            return
        error = task.exception()
        if error is not None:
            self.agent.log(f"[error] Session retirement failed: {error}")

    def record_failure(
        self,
        event: AgentFail,
        state: type[FailedSessionDisposition] = FailedSessionDisposition,
    ) -> None:
        """Retain and publish every terminal failure through the session owner."""
        self.close()
        self.settled.set()
        self.disposition = state(event)
        self.agent.events.publish(event)
        self.begin_retirement()

    def session_failed(self, failure: ACPFailure) -> None:
        self.record_failure(
            LogAgentFail(failure.title, failure.feedback, log_path=self.agent.presentation.log_path),
            RefusedSessionDisposition,
        )

    def startup_failed(self, details: str) -> None:
        self.record_failure(
            LogAgentFail("ACP session startup failed", details=details,
                         log_path=self.agent.presentation.log_path),
            FailedSessionDisposition,
        )

    @property
    def supports_images(self):
        prompt = self.capabilities.prompt_capabilities
        return prompt is not None and prompt.image

    @property
    def ready(self):
        return self.connected and self.settled.is_set()

    @property
    def supports_load(self):
        return self.capabilities.load_session

    def starting(self) -> None:
        """Starting clears readiness before any asynchronous work."""
        self.connected = False
        self.settled.clear()
        self.agent.controller.reset_configuration()

    def closed(self) -> None:
        self.connected = False

    async def touch(self) -> None:
        if self.pk is not None:
            await DB().session_update_last_used(self.pk)

    def coordinated_title(self, title: str) -> None:
        """Present the thread's title; the saved session title stays the tab's own.

        The session row was written with its title when the session was created,
        and renaming a tab rewrites it. Nothing on the wire rewrites it: adopting
        the thread's title here renamed a tab the reader had already labelled,
        which is what they saw as the name changing once Toad connected.
        """
        self.agent.events.publish(core_events.SessionInfoUpdate(self.chosen_name or title))
        if self.chosen_name is not None:
            self.agent.rename_chosen_title(self.chosen_name)

    async def run(self) -> None:
        """The main logic of the Agent."""
        if constants.ACP_INITIALIZE:
            self.connected = False
            try:
                await self.initialize()
                if self.agent.controller.session.bound:
                    if not self.supports_load:
                        self.record_failure(UnsupportedResumeAgentFail(
                            "Resume not supported",
                            f"{self.agent.definition.name} does not currently support resuming sessions.",
                        ))
                        return
                    await self.load()
                    await self.touch()
                else:
                    await self.new()
                self.connected = True
            except RequestError as error:
                # The handshake has not accepted a prompt, regardless of the
                # server's reason for refusing this attachment.
                failure = replace(RequestFailure.from_error(error).failure,
                                  input_state=NotSentInput)
                self.session_failed(failure)
                return
        self.settled.set()
        self.agent.publish_thread_row_state()
        self.agent.events.publish(AgentReady(session_id=self.agent.session_id, reconnected=self.reconnecting))


    async def reconnect(self, plan: SessionLoadPlan | None = None) -> None:
        """Reattach the existing view after login or an explicit owner start."""
        if self.reconnecting:
            return
        self.reconnecting = True
        try:
            try:
                access = self.agent.controller.transcripts.access
                await access.preparation.run_thread(lambda: access.selection)
            except RouteChangedError as error:
                self.startup_failed(f"Reconnect blocked before restart: {error}")
                return
            await self.agent.stop()
            self.load_plan = plan or EnsuringSessionLoadPlan()
            self.settled.clear()
            await self.agent.start((self.agent.process,))
            try:
                await asyncio.wait_for(
                    self.settled.wait(), timeout=self.reconnect_timeout_seconds)
            except TimeoutError:
                self.startup_failed(
                    f"Reconnect timed out after {self.reconnect_timeout_seconds} seconds "
                    "waiting for the session handshake to settle."
                )
        except RequestError as error:
            self.startup_failed(f"Reconnect failed: {type(error).__name__}: {error}")
        finally:
            self.reconnecting = False


    async def reconnect_after_login(self) -> None:
        """Only a session that is ready after its restart counts as a finished login."""
        await self.reconnect()
        if not self.ready:
            raise ValueError(self.disposition.refusal_notice)

    async def authenticate(self, method_id: str) -> None:
        authority = ClientSessionRequest(self.agent, self.agent.session_id)
        authority.require()
        await self.agent.process.rpc.authenticate(method_id)
        authority.require()
        await self.initialize(force=True)
        authority.require()


    async def initialize(self, *, force: bool=False) -> None:
        """The connection owns its original initialization response."""
        authority = ClientSessionRequest(self.agent, self.agent.session_id)
        authority.require()
        response = self.agent.process.initialization
        if response is None or force:
            response = await self.agent.process.rpc.initialize(
                PROTOCOL_VERSION,
                schema.ClientCapabilities(fs=schema.FileSystemCapabilities(
                    read_text_file=True, write_text_file=True), terminal=True,
                    auth=schema.AuthCapabilities(terminal=os.name != "nt"),
                    elicitation=schema.ElicitationCapabilities(
                        form=schema.ElicitationFormCapabilities())),
                schema.Implementation(name=toad.NAME, title=toad.TITLE, version=toad.get_version()),
            )
            authority.require()
            assert response is not None
            self.agent.process.initialization = response
        authority.require()


    async def new(self) -> None:
        """Create a new session."""
        authority = ClientSessionRequest(self.agent, self.agent.session_id)
        authority.require()
        cursor_token = self.agent._private_cursor.begin(NoAcpSessionId())
        queue_token = self.agent.queue_attachment.begin(NoAcpSessionId())
        self.agent._post_private_cursor()
        self.agent._post_queue_view()
        response = await self.agent.process.rpc.new_session(
            str(self.agent.project_root_path), mcp_servers=[])
        authority.require()
        if not self.agent._private_cursor.is_current_request(cursor_token):
            return
        assert response is not None
        self.agent.session_id = FieldCodec.decode(AcpSessionId, response.session_id)
        authority = ClientSessionRequest(self.agent, self.agent.session_id)
        await self.agent.comms_consumer_class(
            self.agent, self.agent.session_id,
            cursor_token=cursor_token, queue_token=queue_token,
        ).consume_metadata(response.field_meta)

        if self.pk is not None:
            await DB().session_started(self.pk, self.agent.session_id)
            authority.require()
        elif self.supports_load:
            db = DB()
            session_name = (
                self.chosen_name
                if self.chosen_name is not None
                else self.agent.source_title
            )
            session_pk = await db.session_new(
                session_name,
                self.agent.definition.name,
                self.agent.definition.identity,
                self.agent.session_id,
                protocol="acp",
                meta=SessionMeta(
                    cwd=Checkout(self.agent.project_root_path), agent_data=self.agent.definition
                ),
            )
            authority.require()
            if not self.agent._private_cursor.is_current_request(cursor_token):
                return
            self.pk = session_pk
            authority.require()

        if not self.agent._private_cursor.is_current_request(cursor_token):
            return
        self.publish_configuration(response)


    async def load(self) -> None:
        authority = ClientSessionRequest(self.agent, self.agent.session_id)
        authority.require()
        assert self.agent.controller.session.bound, "Session id must be set"
        request_session_id = self.agent.session_id
        cursor_token = self.agent._private_cursor.begin(request_session_id)
        queue_token = self.agent.queue_attachment.begin(request_session_id)
        self.agent._post_private_cursor()
        self.agent._post_queue_view()
        cwd = str(self.agent.project_root_path)
        if self.pk is not None:
            db = DB()
            session = await db.session_get(self.pk)
            authority.require()
            if not self.agent._private_cursor.is_current_request(cursor_token):
                return
            if session is not None:
                for session_cwd in session.meta_json.cwd.present():
                    cwd = str(session_cwd)
                if agent_data := session.meta_json.agent_data:
                    self.agent.definition = agent_data

        plan, self.load_plan = self.load_plan, EnsuringSessionLoadPlan()
        try:
            response = await self.agent.process.rpc.load_session(
                cwd, request_session_id, mcp_servers=[], **(plan.metadata() or {}))
        except RequestError as error:
            authority.require()
            if self.agent.queue_attachment.is_current_request(queue_token):
                if failed_command := FailedSessionLoadPlan.from_failure(error.data):
                    self.load_plan = failed_command
            raise
        authority.require()
        if (
            not self.agent._private_cursor.is_current_request(cursor_token)
            or self.agent.session_id != request_session_id
        ):
            return
        assert response is not None
        owner = IncompatibleOwner.from_failure(response.field_meta)
        if owner is not None:
            self.agent.queue_attachment.unavailable = HistoryOnlyQueueProjection(owner)
        await self.agent.comms_consumer_class(
            self.agent, self.agent.session_id,
            cursor_token=cursor_token, queue_token=queue_token,
        ).consume_metadata(response.field_meta)
        if owner is not None:
            self.disposition = HistoryOnlySessionDisposition(self, owner)

        self.publish_configuration(response)


    async def set_name(self, name: str) -> None:
        """The user or agent process named this session.

        The name sticks: no later presented title replaces it. Naming it
        again with the name it already carries does nothing.
        """
        if self.chosen_name == name:
            return
        self.chosen_name = name or None
        await self.agent.rename_coordination(name)
        if self.pk is None:
            return
        db = DB()
        await db.session_update_title(self.pk, name)


    def publish_configuration(self, response) -> None:
        self.load_plan = SessionLoadPlan.at_response(response.field_meta)
        self.agent.configuration.receive(response.config_options)


class ShellCommand(DeclaredFamily, affix="ShellCommand"):
    @classmethod
    def current(cls):
        return cls.member_named(os.name)()

    @abstractmethod
    def argv(self, command: str, *, accepts_comms_root: bool = False) -> tuple[str, ...]: ...


class PosixShellCommand(ShellCommand):
    def argv(self, command, *, accepts_comms_root=False):
        if accepts_comms_root:
            # Core appends the typed launch arguments after this shell's $0.
            # Without $@ they become shell positionals, not ACP child arguments.
            return ("/bin/sh", "-c", f'{command} "$@"', "toad-acp")
        return ("/bin/sh", "-c", command)


class NtShellCommand(ShellCommand):
    def argv(self, command, *, accepts_comms_root=False):
        return (os.environ.get("COMSPEC", "cmd.exe"), "/c", command)


class AgentProcess(Client):
    def __init__(self, agent) -> None:
        self.agent = agent
        self.env = None
        self.cwd = None
        self.route_selection = None
        self.process = None
        self.connection: ClientSideConnection | None = None
        self.runner = None
        self.retirement = None
        self.sessions = set()
        self.initialization = None
        self.command = None
        self.attachment_lock = asyncio.Lock()
        self._incoming: ContextVar[dict] = ContextVar('acp_incoming')

    @property
    def rpc(self) -> ClientSideConnection:
        if self.connection is None:
            raise ConnectionError('ACP process is not connected')
        return self.connection

    def has_shared_session_to_close(self) -> bool:
        """Whether this process is still live and shared by another session."""
        return self.retirement is None and len(self.sessions) > 1

    def accepts_attachment(self, agent, env: dict[str, str], cwd: str, selection: RouteSelection):
        response = self.initialization
        capabilities = response.agent_capabilities if response is not None else None
        lifecycle = capabilities.session_capabilities if capabilities is not None else None
        return (self.runner is not None and not self.runner.done()
                and self.retirement is None and self.process is not None
                and self.process.returncode is None
                and lifecycle is not None and lifecycle.close is not None
                and self.command == agent.command and self.env == env
                and self.cwd == cwd and self.route_selection == selection
                and agent.session_id.bound
                and all(member.agent.session_id != agent.session_id for member in self.sessions))

    async def start(self, agent, processes: tuple[AgentProcess, ...]=()):
        agent.session.reopen()
        agent.session.starting()
        await asyncio.to_thread(
            agent.presentation.log_path.parent.mkdir, parents=True, exist_ok=True)
        env = os.environ.copy()
        cwd = str(agent.project_root_path.resolve())
        selection = agent.controller.transcripts.access.selection
        if not agent.session.accepts_updates:
            return self
        for connection in dict.fromkeys((self, *processes)):
            if connection.accepts_attachment(agent, env, cwd, selection):
                agent.process = connection
                connection.sessions.add(agent.session)
                agent.controller.replace_terminal_session()
                agent.session.start()
                return connection
        connection = AgentProcess(agent) if self.sessions else self
        connection.agent = agent
        connection.env, connection.cwd, connection.route_selection = env, cwd, selection
        connection.command = agent.command
        connection.initialization = None
        connection.retirement = None
        agent.process = connection
        connection.sessions.add(agent.session)
        agent.controller.replace_terminal_session()
        connection.runner = asyncio.create_task(connection.run())
        return connection

    async def prompt(self, agent, content, metadata: dict[str, JsonValue], require: Callable[[], None]):
        """The agent-comms-acp child writes the prompt under Core's maintenance gate."""
        access = agent.controller.transcripts.access
        await access.preparation.run_thread(partial(access.require, self.route_selection))
        require()
        return await self.rpc.prompt(agent.session_id, content, **metadata)

    def observe_stream(self, event: StreamEvent) -> None:
        """Keep the original frame with its SDK handler."""
        if event.direction is StreamDirection.INCOMING:
            # SDK creates the handler task immediately after this observer; its
            # context captures this frame, independently of later notifications.
            self._incoming.set(event.message)
            sender = 'agent'
        else:
            sender = 'client'
        line = f'[{sender}] {json.dumps(event.message)}'
        for session in tuple(self.sessions):
            session.agent.log(line)

    def recipient(self, session_id: str):
        selected = FieldCodec.decode(AcpSessionId, session_id)
        members = tuple(member.agent for member in self.sessions if member.accepts_updates)
        for agent in members:
            if agent.session.accepts_session(selected):
                return agent
        if len(members) == 1 and not members[0].controller.session.bound:
            return members[0]
        raise RequestError.invalid_params({'details': 'ACP session is retired or unknown'})

    async def request_permission(
        self,
        session_id: str,
        tool_call: schema.ToolCallUpdate,
        options: list[schema.PermissionOption],
        **kwargs: JsonValue,
    ):
        agent = self.recipient(session_id)
        return await agent.session.start_operation(
            agent.permissions.request_permission(session_id, options, tool_call, kwargs))

    async def session_update(
        self,
        session_id: str,
        update: schema.UserMessageChunk
        | schema.AgentMessageChunk
        | schema.AgentThoughtChunk
        | schema.ToolCallStart
        | schema.ToolCallProgress
        | schema.AgentPlanUpdate
        | schema.AgentPlanContentUpdate
        | schema.AgentPlanRemovedUpdate
        | schema.AvailableCommandsUpdate
        | schema.CurrentModeUpdate
        | schema.ConfigOptionUpdate
        | schema.SessionInfoUpdate
        | schema.UsageUpdate,
        **kwargs: JsonValue,
    ) -> None:
        agent = self.recipient(session_id)
        notification = schema.SessionNotification.model_construct(
            session_id=session_id, update=update, field_meta=kwargs or None)
        raw = self._incoming.get()['params']['update']
        await agent.session.start_operation(agent.updates.receive(notification, raw))

    async def read_text_file(
        self,
        session_id: str,
        path: str,
        line=None,
        limit: Optional[int] = None,
        **kwargs: JsonValue,
    ):
        agent = self.recipient(session_id)
        return await agent.session.start_operation(asyncio.to_thread(
            agent.files.read_text_file, session_id, path, line, limit))

    async def write_text_file(self, session_id: str, path: str, content: str, **kwargs: JsonValue):
        agent = self.recipient(session_id)
        return await agent.session.start_operation(asyncio.to_thread(
            agent.files.write_text_file, session_id, path, content))

    async def create_terminal(
        self,
        session_id: str,
        command: str,
        args=None,
        env=None,
        cwd=None,
        output_byte_limit=None,
        **kwargs: JsonValue,
    ):
        agent = self.recipient(session_id)
        return await agent.session.start_operation(agent.controller.terminal_create(
            session_id, command, kwargs, args, cwd, env, output_byte_limit))

    async def terminal_output(self, session_id: str, terminal_id: str, **kwargs: JsonValue):
        agent = self.recipient(session_id)
        return await agent.session.start_operation(
            agent.controller.terminal_output(session_id, terminal_id, kwargs))

    async def release_terminal(self, session_id: str, terminal_id: str, **kwargs: JsonValue):
        agent = self.recipient(session_id)
        return await agent.session.start_operation(
            agent.controller.terminal_release(session_id, terminal_id, kwargs))

    async def wait_for_terminal_exit(self, session_id: str, terminal_id: str, **kwargs: JsonValue):
        agent = self.recipient(session_id)
        return await agent.session.start_operation(
            agent.controller.terminal_wait_for_exit(session_id, terminal_id, kwargs))

    async def kill_terminal(self, session_id: str, terminal_id: str, **kwargs: JsonValue):
        agent = self.recipient(session_id)
        return agent.controller.terminal_kill(session_id, terminal_id, kwargs)

    async def create_elicitation(self, message: str, mode: schema.ElicitationMode, **kwargs: JsonValue):
        if not isinstance(mode, schema.ElicitationFormSessionMode):
            raise RequestError.method_not_found('elicitation/create')
        agent = self.recipient(mode.session_id)
        return await agent.session.start_operation(
            agent.permissions.request_elicitation(mode.session_id, message, mode.requested_schema))

    async def complete_elicitation(self, elicitation_id: str, **kwargs: JsonValue):
        raise RequestError.method_not_found('elicitation/complete')

    async def ext_method(self, method: str, params: dict[str, JsonValue]):
        raise RequestError.method_not_found(f'_{method}')

    async def ext_notification(self, method: str, params: dict[str, JsonValue]) -> None:
        self.agent.log(f'[ACP unsupported notification] _{method}: {params}')

    def on_connect(self, conn: ClientSideConnection) -> None:
        pass

    async def retire(self) -> None:
        for session in tuple(self.sessions):
            session.close()
            for task in tuple(session.responses):
                task.cancel()
        if self.retirement is None:
            self.retirement = asyncio.create_task(self._retire())
        await join_retirement(self.retirement)

    async def _retire(self) -> None:
        try:
            async with AsyncResourceRelease() as release:
                if self.process is not None:
                    release.push_async_callback(self.process.stop)
                for session in tuple(self.sessions):
                    release.push_async_callback(session.retire)
                if self.connection is not None:
                    try:
                        await self.connection.close()
                    except (BrokenPipeError, ConnectionResetError) as error:
                        # The SDK joins its sender here; an already closed peer can
                        # leave that sender failed. All sessions are retiring.
                        self.agent.log(f'[ACP transport closed during retirement] {error}')
                    finally:
                        self.connection = None
        finally:
            self.process = None
            self.sessions.clear()

    async def detach(self, session: AgentSession):
        async with self.attachment_lock:
            if session not in self.sessions:
                return
            try:
                await session.disposition.close_on_detach(self, session)
            except BaseException:
                if self.runner is not None:
                    self.runner.cancel()
                raise
            finally:
                self.sessions.discard(session)
            if not self.sessions and self.retirement is None and self.runner is not None:
                self.runner.cancel()

    async def stop(self, agent) -> None:
        agent.session.close()
        await agent.session.retire()
        if not self.sessions:
            if self.runner is not None and self.runner is not asyncio.current_task():
                self.runner.cancel()
                await asyncio.gather(self.runner, return_exceptions=True)
            await self.retire()
            self.runner = None

    async def run(self) -> None:
        try:
            await self.communicate()
        finally:
            await self.retire()

    async def communicate(self) -> None:
        agent = self.agent
        env = (self.env or os.environ).copy()
        env['TOAD_CWD'] = str(Path('./').absolute())
        if (command := self.command) is None:
            agent.session.startup_failed('No run command for this OS')
            return
        try:
            accepts_root = agent.definition.accepts_comms_root
            launch = LaunchRoot.from_path(self.route_selection.root)
            process = self.process = await AttachedChild.start(
                (*ShellCommand.current().argv(command, accepts_comms_root=accepts_root),
                 *(launch.arguments() if accepts_root else ())),
                env=LaunchRoot.environment(env), cwd=self.cwd,
                stdio=StreamingChildStdio(limit=10 * 1024 * 1024),
            )
        except (FileNotFoundError, PermissionError) as error:
            agent.session.startup_failed(str(error))
            return
        assert process.stdout is not None
        assert process.stdin is not None
        self.connection = ClientSideConnection(
            self, process.stdin, process.stdout, observers=[self.observe_stream])
        agent.session.start()
        outcome = await process.wait()
        fail_details = await process.stderr_tail()
        for session in tuple(self.sessions):
            if not session.accepts_updates:
                continue
            if not outcome.successful:
                session.agent.log(f'[error] {fail_details}')
                session.record_failure(LogAgentFail(
                    f'Agent {outcome.summary}',
                    details=fail_details, log_path=session.agent.presentation.log_path))
            elif not session.settled.is_set():
                session.startup_failed('ACP process closed before session initialization completed.')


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
