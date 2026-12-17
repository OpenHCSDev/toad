"""Thread menu declarations own presentation, input collection and execution."""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path

from agent_comms.cli_support.cli_failures import CLI_FAILURES
from agent_comms.cli_verbs.cli_command import TargetAction, TargetEdit
from agent_comms.cli_verbs.cli_result import CliResult
from agent_comms.transport.tools.sidebar import (
    CommsTargetEditTool,
)
from formbridge.operations import OperationKind

from toad.client.pending import ActionRunning, awaited
from toad.client.commands import SharedTargetContext
from toad.client.host import CommsHost
from toad.core import events as core_events


@awaited(ActionRunning)
class ThreadActionRun(OperationKind):
    """One accepted thread action writing its edit through Core."""


@awaited(ActionRunning)
class CommandFieldsPreparation(OperationKind):
    """Prepares a command's editable fields off the loop, then opens its form."""


class ThreadActions:
    """One actual task per subject owns pending status and guarded completion."""

    def __init__(self, app: CommsHost) -> None:
        self.app = app
        self.requests: dict[str | Path, ThreadActionExecution] = {}

    @property
    def pending(self) -> dict[str | Path, str]:
        return {name: execution.action.pending for name, execution in self.requests.items()}

    def invoke(self, action: ThreadAction, subject: str, *, source_root: Path) -> None:
        app = self.app
        selected = app.coordination_access.selected(source_root)
        if any(target in self.requests for target in action.resources):
            app.show_info(f"An action for {subject} is already in progress", "Session action")
            return
        execution = ThreadActionExecution(self, action, selected, subject)
        for target in action.resources:
            self.requests[target] = execution
        app.events.publish(core_events.ThreadRowStateChanged(action.threads))

    def finished(self, execution: ThreadActionExecution) -> None:
        for target in execution.action.resources:
            if self.requests.get(target) is execution:
                del self.requests[target]
        self.app.events.publish(core_events.ThreadRowStateChanged(execution.action.threads))

    async def close(self) -> None:
        # Domain writes already accepted at their sink must finish, not be
        # reported as absent because a UI task was cancelled during shutdown.
        # A failed action was already reported or raised to the app by its operation.
        await self.app.wait_operations(ThreadActionRun)


class ThreadActionExecution:
    """An accepted UI operation owns only its task and captured route resource."""
    def __init__(self, owner, action, selected, subject):
        self.owner, self.action, self.selected = owner, action, selected
        self.subject = subject
        owner.app.run_operation(ThreadActionRun, self.run)

    def apply(self):
        return self.owner.app.coordination_access.write(
            self.selected, self.action.context.observed.core.call,
            CommsTargetEditTool(edit=self.action.request))

    async def run(self):
        app = self.owner.app
        try:
            result = await app.preparation.run_thread(self.apply)
        except CLI_FAILURES as error:
            # Core declares these as answers to report, the way its CLI reports them.
            app.show_error(error, self.action.definition.label)
        else:
            # Original start result owns whether a connection changed. This is
            # native connection resource refresh, never backend status mutation.
            await self.action.completed(app, self.selected, result)
        finally:
            # The action's store writes reach views through Core's observation.
            self.owner.finished(self)


@dataclass(frozen=True)
class ThreadAction:
    """A native edit resource borrowing one backend-declared command projection."""
    definition: TargetAction
    request: TargetEdit
    context: SharedTargetContext

    @property
    def resources(self):
        return self.definition.targets or (self.context.project.path,)

    @property
    def threads(self) -> frozenset[str]:
        return frozenset(self.definition.targets)

    @property
    def pending(self):
        return self.definition.label + '…'

    async def completed(self, app, selected, result: CliResult):
        await app.session_navigation.retire_missing()
        await app.session_navigation.reconnect(selected, result.reconnect_targets())
        for target in result.open_targets():
            await app.thread_navigation.open_named(owner_mode=self.context.mode,
                project_path=self.context.project, name=target,
                settings_context=self.context.settings_context)
        result.show(app, self.definition.label, self.context.title)

    @classmethod
    async def submit(cls, ctx, definition, arguments):
        """Both presentations execute through the original guarded target writer."""
        def prepare():
            ctx.current()
            return TargetEdit(declaration=definition.declaration,
                target=definition.declaration.selected_targets(ctx.selection),
                arguments=arguments, confirmed=bool(definition.edited(arguments).confirmation),
                channel=definition.channels, project=ctx.project)
        request = await ctx.app.preparation.run_thread(prepare)
        ctx.app.thread_actions.invoke(cls(definition, request, ctx), ctx.title,
                                     source_root=ctx.observed.root)

    @classmethod
    def collect(cls, ctx, definition):
        # A menu's target tab may be closed or a channel. Navigation owns the
        # opening source: the current thread itself, or home for a conversation.
        navigation = ctx.app.workspace_sessions.navigation_owner().navigation_context
        ctx = replace(ctx, mode=navigation.owner_mode)

        async def accepted(arguments):
            if arguments is None:
                return
            await cls.submit(ctx, definition, arguments)

        async def prepare():
            if definition.editable_fields or definition.confirmation:
                origin = ctx.app.capture_command_origin()
                fields = await ctx.app.preparation.run_thread(lambda: definition.editable_fields)
                ctx.current()
                if origin.current():
                    await accepted(await origin.edit(definition, ctx.title, fields, ctx.observed.core))
            else:
                await accepted({})
        ctx.app.run_operation(CommandFieldsPreparation, prepare)
