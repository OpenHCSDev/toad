import shutil

from agent_comms.execution.shell_command import Command
from agent_comms.execution.terminal_environment import login_shell
from textual.app import ComposeResult
from textual import work
from textual import containers
from textual import getters
from textual.content import Content
from toad.widgets.acting_button import DismissButton
from toad.native_style import FillHeight, FillWidth
from toad.screens.modal import CenteredDismissibleScreen


from toad.terminal_execution import TerminalExecution
from toad.client.agent_schema import AgentDefinition
from toad.catalog_actions import CatalogCommandAction
from toad.core.source_events import CommandComplete
from toad.core_event_carrier import CoreEventReceiver
from metaclass_registry.mro_dispatch import handles
from textual.events import Mount
from textual import on
import os
from typing import ClassVar
from live_surfaces.terminal.ansi import TerminalDamage, WholeTerminal
from textual.css.native import DeclaresTheme, Keyword, NativeDeclaration, Percent, TextVariable, Variable
from textual.css.styles import Styles
from ui_theme.scheme import ErrorColour, PrimaryColour, SuccessColour
from toad.widgets.terminal import ExecutionTerminal
from textual.events import Unmount


class CommandFrame(DeclaresTheme):
    """The frame of a catalog command that has not finished."""

    native_theme: ClassVar[tuple[NativeDeclaration, ...]] = (
        NativeDeclaration.of(Styles.border, Keyword("tab"), Variable(PrimaryColour.name)),
    )

class SucceededCommandFrame(CommandFrame):
    native_theme = (
        NativeDeclaration.of(Styles.border, Keyword("tab"), TextVariable(SuccessColour.name), Percent(70)),
    )

class FailedCommandFrame(CommandFrame):
    native_theme = (
        NativeDeclaration.of(Styles.border, Keyword("tab"), TextVariable(ErrorColour.name), Percent(50)),
    )

class CommandPane(CoreEventReceiver, ExecutionTerminal):
    native_theme = (NativeDeclaration.of(Styles.background, Keyword("black"), Percent(10)),)
    frame: type[CommandFrame] = CommandFrame

    def __init__(self, execution: TerminalExecution):
        self.execution = execution
        super().__init__()
        self.set_state(execution.state)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.padding = (1, 1)

    def native_declarations(self) -> tuple[NativeDeclaration, ...]:
        return (*super().native_declarations(), *self.frame.declared_theme())

    @property
    def return_code(self) -> int | None:
        return self.execution.operation.outcome().return_code

    def present_execution(self, damage: TerminalDamage) -> None:
        self.project_state(damage)

    async def execute(self, execution: TerminalExecution, *, final: bool = True) -> None:
        self.execution.detach(self)
        self.execution = execution
        execution.attach(self)
        self.anchor()
        try:
            await self.wait_for_refresh()
            self.update_size(*self.scrollable_content_region.size)
            await execution.start()
            completion = await execution.operation.wait()
            self.project_state(WholeTerminal())
            if final:
                self.frame = (FailedCommandFrame, SucceededCommandFrame)[completion.successful]
                self.app.update_styles(self)
                self.publish_core(CommandComplete(completion.return_code))
        finally:
            # The native worker may be cancelled before async Unmount runs.
            # Joining the original operation also covers cancelled acquisition.
            await execution.close()

    async def cancel_command(self) -> None:
        await self.execution.close()

    @on(Unmount)
    async def on_unmount(self) -> None:
        await self.cancel_command()

if __name__ == "__main__":
    from textual.app import App, ComposeResult
    from textual.content import Content

    COMMAND = login_shell(os.environ)
    # COMMAND = "python test_input.py"

    # COMMAND = "htop"
    # COMMAND = "python test_scroll_margins.py"

    # COMMAND = "python cpr.py"

    COMMAND = "python test_input.py"

    class CommandApp(App):
        def compose(self) -> ComposeResult:
            yield CommandPane(TerminalExecution(Command.for_script(COMMAND)))

        @on(Mount)
        def on_mount(self) -> None:
            command_pane = self.query_one(CommandPane)
            command_pane.border_title = Content(COMMAND)
            self.run_worker(command_pane.execute(command_pane.execution))

    app = CommandApp()
    app.run()


UV_INSTALL = "curl -LsSf https://astral.sh/uv/install.sh | sh"


class ActionFrame(FillHeight, containers.VerticalGroup):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.margin = (3, 6)
        self.styles.max_height = 48


class ActionButton(FillWidth, DismissButton):
    """Its look is its bases."""


class OkButton(ActionButton):
    """Closes the modal with the command's return code once it has finished."""


class ActionModal(CoreEventReceiver, CenteredDismissibleScreen[int]):
    """Executes an action command."""

    command_pane = getters.query_one(CommandPane)
    ok_button = getters.query_one(OkButton)

    def __init__(
        self,
        action: CatalogCommandAction,
        agent: AgentDefinition,
        command: str,
        *,
        env: dict[str, str] | None = None,
        cwd: str | None = None,
    ) -> None:
        self.operation = action
        self.agent = agent
        self.command = Command.for_script(command, env=env or {}, cwd=cwd or "")
        super().__init__()

    def compose(self) -> ComposeResult:
        with ActionFrame():
            yield CommandPane(TerminalExecution(
                self.command
            ))
            with containers.HorizontalGroup():
                yield ActionButton("Cancel")
                yield OkButton("OK", disabled=True)

    def enable_button(self) -> None:
        self.ok_button.loading = False
        self.ok_button.disabled = False
        self.ok_button.focus()

    @handles(CommandComplete)
    def on_command_complete(self, event: CommandComplete) -> None:
        self.operation.command_complete(self, event.return_code)

    @on(Mount)
    def on_mount(self) -> None:
        self.ok_button.loading = True
        self.command_pane.border_title = Content(self.operation.description)
        self.command_pane.focus()
        self.run_command()

    @work()
    async def run_command(self) -> None:
        """Write and execute the command."""
        self.command_pane.anchor()
        execution = self.command_pane.execution
        if self.operation.command.bootstrap_uv and shutil.which("uv") is None:
            # Bootstrap UV if required
            await self.command_pane.write(f"$ {UV_INSTALL}\n")
            bootstrap = TerminalExecution(
                Command.for_script(UV_INSTALL),
                state=execution.state,
            )
            await self.command_pane.execute(bootstrap, final=False)

        await self.command_pane.write(f"$ {execution.command.script}\n")
        await self.command_pane.execute(execution)
        self.app.application.usage.publish(
            "agent-action",
            action=self.operation.name,
            agent=self.agent.identity,
            fail=self.command_pane.return_code != 0,
        )


    def dismiss_control(self) -> None:
        self.dismiss(self.command_pane.return_code)
