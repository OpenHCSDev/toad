"""Textual task picker using the original styled terminal viewport, without input."""

from agent_comms.transport.terminal_wire import TerminalGeometry
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.events import Mount, Unmount
from textual.widgets import Button, Select, Static

from toad.client.task_panel import TaskPanelView
from toad.client.view_settings import ViewSettingsOwner
from toad.widgets.sidebar_panel import VerticalSidebarPanel
from toad.widgets.terminal import Terminal


class TaskTerminal(Terminal, can_focus=False):
    """A borrowed recorded screen has no process or stdin to acquire."""


class TasksPanel(TaskPanelView, VerticalSidebarPanel):
    screen_view: TaskTerminal

    DEFAULT_CSS = """
    TasksPanel {
        height: 1fr;
        #task-picker { height: 3; }
        #task-choice { width: 1fr; }
        #task-refresh { width: auto; min-width: 0; }
        #task-status { height: auto; }
        TaskTerminal { width: 1fr; height: 1fr; }
    }
    """

    def __init__(self, scope: ViewSettingsOwner) -> None:
        super().__init__()
        self.task_scope = scope
        self.init_task_view()
        self.screen_view = TaskTerminal()

    def compose(self) -> ComposeResult:
        with Horizontal(id="task-picker"):
            yield Select(
                [(choice.label, index) for index, choice in enumerate(self.task_choices)],
                value=0, allow_blank=False, id="task-choice",
            )
            yield Button("Refresh", id="task-refresh")
        yield Static(id="task-status")
        yield self.screen_view

    @property
    def task_geometry(self) -> TerminalGeometry:
        size = self.screen_view.scrollable_content_region.size
        return TerminalGeometry(max(1, size.width), max(1, size.height))

    @on(Mount)
    def _mounted(self) -> None:
        self.present_no_task()
        self.bind_task_scope(self.task_scope)

    @on(Unmount)
    def _unmounted(self) -> None:
        self.retire_task_view()

    @on(Button.Pressed, "#task-refresh")
    def _refresh_pressed(self) -> None:
        self.request_task_catalog()

    @on(Select.Changed, "#task-choice")
    def _picked(self, event: Select.Changed) -> None:
        match event.value:
            case int(index):
                self.select_task(index)
            case _:
                raise ValueError("The task picker requires a declared choice")

    def present_task_choices(self, selected: int) -> None:
        choice = self.query_one("#task-choice", Select)
        with self.prevent(Select.Changed):
            choice.set_options(
                (item.label, index) for index, item in enumerate(self.task_choices)
            )
            choice.value = selected

    def present_task_status(self, text: str) -> None:
        self.query_one("#task-status", Static).update(text)

    def present_task_tooltip(self, text: str) -> None:
        self.query_one("#task-status", Static).tooltip = text
