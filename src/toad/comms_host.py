"""Native Textual application capabilities for the Comms route and observation owners.

Inherits the shared CommsHost contract from toad.client.host; adds Textual-specific
capabilities (ThemedApp, CoreEventReceiver, BusPickerHost) and the fields the
observation layer needs from the native app.
"""

import asyncio
from abc import abstractmethod
from collections.abc import Awaitable, Callable
from typing import Never

from formbridge.operations import OperationKind

from agent_comms.execution.launch_runtime import LaunchRuntime
from agent_comms.projects.checkouts import Checkout

from toad.client.bus_selection import BusPickerHost
from toad.client.host import NavigatingHost
from toad.core.link_context_changed import CoreEventStream
from toad.core_event_carrier import CoreEventReceiver
from toad.work_preparation import PreparationRuntime
from textual.timer import Timer
from textual.app import App
from toad.client.application_settings import ApplicationSettings
from rich.console import RenderableType
from toad.preferences import SavedSettings
from textual.screen import Screen
from toad.settings_scope import SettingsScope
from toad.textual_colours import PaletteState, TextualColours, _ThemedAppMeta


class CommsHost[Source](
    CoreEventReceiver,
    BusPickerHost,
    ApplicationSettings,
    SettingsScope,
    App,
    NavigatingHost[Source],
    metaclass=_ThemedAppMeta,
):
    """A themed native app publishes Core events and owns its observation resources.

    The shared host contract comes last in the bases, so Textual's own
    copy_to_clipboard and ThemedApp's show_error answer it; the rest are
    Textual primitives here.
    """

    preparation: PreparationRuntime
    events: CoreEventStream
    project_dir: Checkout

    # Textual's App declares its own notification time ahead of the shared contract in the MRO;
    # Toad's notices last as long as the contract says, on Qt and Textual alike.
    NOTIFICATION_TIMEOUT = NavigatingHost.notice_seconds

    @abstractmethod
    def succeed_onto(self, runtime: LaunchRuntime) -> Never: ...

    def schedule_ui(self, callback: Callable[[], None]) -> None:
        self.call_next(callback)

    def repeat_ui(self, seconds: float, callback: Callable[[], None]) -> Timer:
        return self.set_interval(seconds, callback)

    def delay_ui(self, seconds: float, callback: Callable[[], None]) -> None:
        self.set_timer(seconds, callback)

    def run_operation(self, kind: type[OperationKind], task: Callable[[], Awaitable[None]]) -> None:
        self.run_worker(task, group=kind.group, exclusive=kind.exclusive)

    def cancel_operations(self, kind: type[OperationKind]) -> None:
        self.workers.cancel_group(self, kind.group)

    async def end_operations(self) -> None:
        await asyncio.gather(*(worker.wait() for worker in self.workers.cancel_node(self)),
                             return_exceptions=True)

    async def wait_operations(self, kind: type[OperationKind]) -> None:
        await asyncio.gather(*(worker.wait() for worker in self.workers
                               if worker.node is self and worker.group == kind.group),
                             return_exceptions=True)

    def report_fatal(self, error: Exception) -> None:
        self._handle_exception(error)

    # show_info, show_warning, show_error live on CommsHost base; they dispatch to notify().
    # Textual's App.notify matches the shared signature, so no override needed here.

    def log_error(self, text: str) -> None:
        self.log.error(text)

    def clear_focus(self) -> None:
        self.screen.set_focus(None)

    @property
    def application_running(self) -> bool:
        return self.is_running

    @property
    def display_size(self) -> tuple[int, int]:
        return self.size

    def end_application(self) -> None:
        self.exit()

    colours: TextualColours

    saved_settings: SavedSettings

    def __init__(self) -> None:
        # Line styles read the diff settings, so a themed app holds settings before its colours.
        self.saved_settings = self.open_settings()
        # Textual asks for the colour system and the palette while it builds the app.
        self.colours = TextualColours(self)  # type: ignore[arg-type]
        super().__init__()
        self.colours.register_catalog()

    def open_settings(self) -> SavedSettings:
        """Settings held by this app alone; ClientApplication opens the settings file instead."""
        return SavedSettings()

    def _display(self, screen: Screen, renderable: RenderableType | None) -> None:
        super()._display(screen, renderable)
        self.colours.clock.refresh()

    def watch_app_focus(self, focused: bool) -> None:
        self.colours.clock.refresh()

    def get_color_system(self) -> str:
        return self.colours.depth.name

    def get_css_variables(self) -> dict[str, str]:
        variables = super().get_css_variables()  # type: ignore[misc]
        self.colours.variables_changed(variables, self.color_system)
        return self.colours.variables

    @property
    def ansi_theme(self) -> PaletteState:
        return self.colours.terminal_theme(self.theme)  # type: ignore[attr-defined]
