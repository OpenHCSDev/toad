"""Shared retained-task selection and Core reads; native panels only draw controls."""

from abc import abstractmethod
from dataclasses import dataclass
from functools import partial

from agent_comms.transport.background_runs import BackgroundRun
from agent_comms.transport.terminal_wire import TerminalGeometry
from agent_comms.transport.tools.sidebar import BackgroundRunCatalog, CommsThreadRunsTool
from agent_comms.ui_model.surface_providers.run_output import RunOutputProvider
from formbridge.operations import ExclusiveKind, OperationKind
from live_surfaces.terminal.ansi import TerminalState, WholeTerminal

from toad.client.panel_source import PanelSource
from toad.client.task_output import FollowingTaskOutput, NoTaskOutput, TaskOutputBinding
from toad.client.view_settings import ViewSettingsOwner
from toad.terminal_execution import TerminalScreen
from toad.thread_identity import NoThreadIdentity, SessionIdentity, ThreadIdentity


class TaskCatalogRead(OperationKind, ExclusiveKind):
    """Read the selected task panel; a newer selection retires its earlier read."""


class TaskChoice:
    @property
    def label(self) -> str:
        return "Select a task"

    def catalog_index(self, catalog: BackgroundRunCatalog) -> int:
        return 0

    def open(self, panel: TaskPanelView) -> TaskOutputBinding:
        panel.present_no_task()
        return NoTaskOutput()

    def catalog_refreshed(self, panel: TaskPanelView) -> None:
        panel.clear_task_output()
        panel.present_no_task()


class NoTaskChoice(TaskChoice):
    """The panel has no selected retained execution."""


@dataclass(frozen=True)
class RetainedTaskChoice(TaskChoice):
    run: BackgroundRun

    @property
    def label(self) -> str:
        return f"{self.run.state.summary} · {self.run.work}"

    def catalog_index(self, catalog: BackgroundRunCatalog) -> int:
        return next((index for index, run in enumerate(catalog.runs, 1)
                     if run.same_execution(self.run)), 0)

    def open(self, panel: TaskPanelView) -> FollowingTaskOutput:
        panel.present_task(self.run)
        geometry = panel.task_geometry
        reader = FollowingTaskOutput(
            panel.screen_view, scope=panel.task_scope,
            provider=RunOutputProvider(self.run), width=geometry.width,
        )
        reader.resize(geometry.width, geometry.height)
        return reader

    def catalog_refreshed(self, panel: TaskPanelView) -> None:
        panel.present_task(self.run)


class TaskPanelView(PanelSource):
    screen_view: TerminalScreen
    task_scope: ViewSettingsOwner

    def init_task_view(self) -> None:
        self.task_output: TaskOutputBinding = NoTaskOutput()
        self.task_selection: TaskChoice = NoTaskChoice()
        self.task_choices: tuple[TaskChoice, ...] = (self.task_selection,)
        self._task_identity: SessionIdentity = NoThreadIdentity()

    @property
    def source_identity(self) -> SessionIdentity:
        return self._task_identity

    @property
    @abstractmethod
    def task_geometry(self) -> TerminalGeometry: ...

    def bind_task_scope(self, scope: ViewSettingsOwner) -> None:
        identity = scope.sidebar_thread_identity
        self.task_scope = scope
        if identity != self._task_identity:
            self._task_identity = identity
            self.clear_task_output()
            self.task_selection = NoTaskChoice()
            self.task_choices = (self.task_selection,)
            self.present_task_choices(0)
            self.request_task_catalog()

    def request_task_catalog(self) -> None:
        self.task_scope.app.run_operation(TaskCatalogRead, self._refresh)

    async def _refresh_owner(self, identity: ThreadIdentity, **kwargs) -> None:
        app = self.task_scope.app
        observed = await app.preparation.run_thread(
            partial(app.coordination_access.observing, identity.root),
        )
        catalog = await app.preparation.run_thread(partial(
            observed.core.call, CommsThreadRunsTool(owner=identity.owner),
        ))
        if identity == self.source_identity:
            index = self.task_selection.catalog_index(catalog)
            self.task_choices = (NoTaskChoice(), *(RetainedTaskChoice(run) for run in catalog.runs))
            self.task_selection = self.task_choices[index]
            self.present_task_choices(index)
            self.task_selection.catalog_refreshed(self)

    def select_task(self, index: int) -> None:
        if index < 0:
            raise ValueError("Task selection index must be nonnegative")
        self.clear_task_output()
        self.task_selection = self.task_choices[index]
        self.task_output = self.task_selection.open(self)

    def clear_task_output(self) -> None:
        self.task_output.retire()
        self.task_output = NoTaskOutput()

    def retire_task_view(self) -> None:
        self._task_identity = NoThreadIdentity()
        self.clear_task_output()

    def show_detached_owner(self, text: str) -> None:
        self.show_source_unavailable(text)

    def show_source_unavailable(self, text: str) -> None:
        self.clear_task_output()
        self.present_no_task()
        self.present_task_status(text)

    def present_task(self, run: BackgroundRun) -> None:
        self.present_task_status(f"{run.state.summary} · {run.run_id}")
        self.present_task_tooltip(run.work)

    def present_no_task(self) -> None:
        geometry = self.task_geometry
        self.screen_view.set_state(TerminalState(
            RunOutputProvider.recorded_response,
            width=geometry.width, height=geometry.height,
        ))
        self.screen_view.project_state(WholeTerminal())
        self.present_task_status(NoTaskChoice().label)
        self.present_task_tooltip("")

    @abstractmethod
    def present_task_choices(self, selected: int) -> None: ...

    @abstractmethod
    def present_task_status(self, text: str) -> None: ...

    @abstractmethod
    def present_task_tooltip(self, text: str) -> None: ...
