"""Textual attachment borrows original agent services and projection resources."""

from contextlib import AsyncExitStack
from functools import partial

from live_surfaces.terminal.ansi import TerminalState
from metaclass_registry.mro_dispatch import handles
from textual import containers
from textual.app import ComposeResult
from textual.message import Message
from textual.widget import Widget

from toad.acp.agent_controller import AgentController, ProcessTaskRunner
from toad.acp.permission_controller import PermissionRequest
from toad.acp.terminal_controller import TerminalController
from toad.answer import Answer
from toad.core.link_context_changed import CoreEventStream, Publication
from toad.permission_presentation import (
    DialogPermissionPresentation,
    DiffPermissionPresentation,
    InlinePermissionPresentation,
)
from toad.screens.permissions import PermissionReview
from toad.shell_output import ShellCommandOutput, ShellOutput, ShellTerminalOutput
from toad.surface_binding import ViewSurfaceBinding
from toad.terminal_execution import TerminalExecution
from toad.tool_output import ToolOutput, ToolOutputPart, decode_content
from toad.widgets.outgoing_message import OutgoingMessage
from toad.widgets.shell_terminal import ShellTerminal
from toad.widgets.terminal_tool import TerminalTool
from toad.widgets.tool_call import ToolCall
from toad.widgets.tool_content import ToolContent
from toad.block_navigation import ConversationBlock
from textual.css.native import Keyword, NativeDeclaration, Percent, Variable
from textual.css.styles import Styles
from textual.highlight import highlight
from textual.widgets import Static
from toad.client.block_claim import CommitBarrier
from ui_theme.scheme import ForegroundColour, PrimaryColour
from toad.native_style import PrimaryText, RightMargin
from toad.widgets.non_selectable_label import NonSelectableLabel


class ShellPrompt(RightMargin, PrimaryText, NonSelectableLabel):
    """The `$` before a shell command."""

class ShellResult(ConversationBlock, CommitBarrier, containers.HorizontalGroup):
    native_theme = (
        NativeDeclaration.of(Styles.border_left, Keyword("blank"), Variable(PrimaryColour.name)),
        NativeDeclaration.of(Styles.background, Variable(ForegroundColour.name), Percent(4)),
    )

    def __init__(
        self,
        source: ShellCommandOutput,
        *,
        disabled: bool = False,
    ) -> None:
        self.source = source
        super().__init__(disabled=disabled)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.padding = (1, 0)
        self.styles.margin = (1, 1, 1, 0)

    def compose(self) -> ComposeResult:
        yield ShellPrompt("$", markup=False)
        yield Static(highlight(self.source.command, language="sh"))

    def get_clipboard_text(self) -> str:
        return self.source.command



class ACPToolCallContent(containers.VerticalGroup):

    def __init__(
        self,
        content: tuple[ToolOutputPart, ...],
    ) -> None:
        self.parts = content
        super().__init__()

    def compose(self) -> ComposeResult:

        content = ToolContent()
        content.update(tuple(block for part in self.parts for block in part.line_blocks))
        yield content


class AttachedSurfaceBinding(ViewSurfaceBinding):
    def __init__(self, target, events: CoreEventStream):
        self.lend(target, target.subscribe_core(events))

    def prepare(self, controller: AgentController) -> None:
        app = self.target.app
        controller.task_runner = ProcessTaskRunner(app.render_processes)

    async def _post_native(
        self,
        message: Publication,
        target,
        widget: Widget,
        retirement: AsyncExitStack,
    ):
        if not self.owns_publication(message, target):
            return False
        retirement.push_async_callback(target.transcript.retire_presentations, target.contents, target.output, [widget])
        await target.post(widget, new_block=True)
        return self.owns_publication(message, target) and widget.is_attached

    async def show_tool_call(self, message, target, status):
        event = message.event
        request = message.publisher.tools.presentation(event).request
        parts = await target.app.preparation.run_thread(
            ToolOutput.capture_projection,
            status,
            event.scope,
        )
        if not self.owns_publication(message, target):
            return
        async with AsyncExitStack() as retirement:
            for part in parts:
                for sent in part.standalone_messages:
                    body = OutgoingMessage(sent.message, row=sent.row, binding=self, request=request)
                    if not await self._post_native(message, target, body, retirement):
                        return
            if not self.owns_publication(message, target):
                return
            shown = [tool for tool in target.contents.query(ToolCall)
                     if tool.tool_call.call.tool_call_id == event.tool_call.call.tool_call_id]
            stale = [tool for tool in shown if tool.binding is not self or tool.request is not request]
            if stale:
                await target.transcript.retire_presentations(target.contents, target.output, stale)
            if not self.owns_publication(message, target):
                return
            current = [tool for tool in shown if tool not in stale]
            for tool in current:
                tool.update_tool_call(status, output_parts=parts)
            if not current:
                tool = ToolCall(status, output_parts=parts, binding=self, request=request,
                                source_claim=message.publisher.tools.presentation(event).source_claim)
                if not await self._post_native(message, target, tool, retirement):
                    return
            if self.owns_publication(message, target):
                retirement.pop_all()

    def prepare_terminal(self, state: TerminalState) -> None:
        target = self.target
        if target is not None:
            state.update_size(*target.get_terminal_dimensions())

    def prepare_shell(self, source) -> None:
        if (target := self.target) is not None:
            target.working_directory = source.working_directory
            source.update_size(*target.get_terminal_dimensions())

    async def present_shell(self, output: ShellOutput) -> None:
        if (target := self.target) is not None:
            await self.dispatch(output, target)

    @handles(ShellCommandOutput)
    async def show_shell_command(self, output: ShellCommandOutput, target):
        if not any(result.source is output for result in target.contents.query(ShellResult)):
            await target.post(ShellResult(output))

    @handles(ShellTerminalOutput)
    async def show_shell_terminal(self, output: ShellTerminalOutput, target):
        if not output.attached:
            terminal = next(
                (terminal for terminal in target.query(ShellTerminal) if terminal.state is output.state), None
            )
            if terminal is None:
                terminal = await target.new_terminal()
            output.attach(terminal)

    def shell_failed(self, error: Exception) -> None:
        if (target := self.target) is not None:
            target.app.show_error(error, "Unable to start shell; check your settings")

    def permission_changed(self, view) -> None:
        view.refresh_bindings()

    @handles(DiffPermissionPresentation)
    async def show_file_permission(
        self,
        presentation: DiffPermissionPresentation,
        view,
        request: PermissionRequest,
    ):
        screen = PermissionReview(request, view, presentation.diffs, self)
        app = view.app
        if not request.watch(self, screen.retire):
            return
        try:
            app.input_attention.require(screen)
            app.input_attention.notify(
                f"{view.agent_title} would like to write files", title="Permissions request", sound="question"
            )
            result = await app.push_screen_wait(screen, mode=view.screen.id)
            request.answer(self, result)
        finally:
            app.input_attention.release(screen)

    @handles(InlinePermissionPresentation)
    async def show_inline_permission(
        self,
        presentation: InlinePermissionPresentation,
        view,
        request: PermissionRequest,
    ):
        parts = tuple(
            preview for item in presentation.parts if (preview := decode_content(item).permission_preview()) is not None
        )

        def answer(answer: Answer):
            request.answer(self, answer)

        ask = view.ask(
            request.options, presentation.title, partial(ACPToolCallContent, parts) if parts else None, answer
        )

        def retire():
            if view.is_attached:
                view.prompt.remove_ask(ask)

        request.watch(self, retire)

    @handles(DialogPermissionPresentation)
    async def show_dialog_permission(
        self,
        presentation: DialogPermissionPresentation,
        view,
        request: PermissionRequest,
    ):
        view.open_dialog(presentation.spec, partial(request.resolve, self))

        def retire():
            if view.is_attached:
                view.prompt.remove_dialog(presentation.spec)
                view.refresh_bindings()

        request.watch(self, retire)

    def schedule_terminal_presentation(self, controller: AgentController):
        if (target := self.target) is not None:
            target.call_later(controller.start_terminal_presentation, target)

    def post(self, message: Message):
        target = self.target
        # MessagePump decides whether to accept messages while closing/closed.
        return target.post_message(message) if target is not None else False

    def publish_terminal(self, controller: TerminalController, terminal_id: str, execution: TerminalExecution):
        return self.post(TerminalTool.Projection(self, controller, terminal_id, execution))

    def owns_terminal(self, projection: TerminalTool.Projection, target):
        """Same original surface, controller lifetime and acquired address."""
        if not self.owns(target):
            return False
        return projection.controller.owner.owns_terminal(
            self, projection.controller, projection.terminal_id, projection.execution,
        )

    async def present_terminal(self, projection: TerminalTool.Projection, target):
        if not self.owns_terminal(projection, target):
            return
        shown = [tool for tool in target.query(TerminalTool) if tool.terminal_id == projection.terminal_id]
        for existing in shown:
            if existing.execution is projection.execution:
                self.attach_terminal_reader(projection.execution, existing)
                return  # Reuse the original bounded rendering resource.
            await existing.remove()  # A replaced ACP controller may reuse its address.
        if not self.owns_terminal(projection, target):
            return
        terminal = TerminalTool(projection.execution, terminal_id=projection.terminal_id)
        await target.post(terminal)
        if not self.owns_terminal(projection, target):
            await terminal.remove()
            return
        self.track_surface_reader(projection.execution, terminal)
