"""A standalone task view borrows the same output subscription as an inline surface."""

from agent_comms.ui_model.surface_providers.run_output import RunOutputProvider
from live_surfaces.terminal.ansi import WholeTerminal
from rich.style import Style

from toad.client.surface_readers import RunOutputReader
from toad.client.view_settings import ViewSettingsOwner
from toad.terminal_execution import TerminalScreen


class TaskOutputBinding:
    """A task panel's current borrowed reader, including the absence of a selection."""

    def retire(self) -> None:
        """An empty selection holds no observation to release."""

    def resize(self, width: int, height: int) -> None:
        """An empty selection has no screen geometry."""


class NoTaskOutput(TaskOutputBinding):
    """No retained task has been selected."""


class FollowingTaskOutput(RunOutputReader, TaskOutputBinding):
    """Follow original Core output into an existing native screen; never acquire stdin."""

    def __init__(
        self,
        screen: TerminalScreen,
        *,
        scope: ViewSettingsOwner,
        provider: RunOutputProvider,
        width: int,
    ) -> None:
        self.screen = screen
        self.surface = provider.open(scope.app.project_dir.path, width=width, padding_style=Style.null())
        self.screen.set_state(self.surface)
        super().__init__(scope=scope, provider=provider)
        self.repaint_all()

    def repaint_all(self) -> None:
        # Native screens coalesce viewport damage and retain their per-row layout caches.
        self.screen.project_state(WholeTerminal())

    def repaint_rows(self, start: int, stop: int) -> None:
        self.repaint_all()

    def resize(self, width: int, height: int) -> None:
        self.surface.update_size(max(1, width), max(1, height))
        self.repaint_all()
