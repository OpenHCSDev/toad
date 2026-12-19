"""Borrowed surface readers shared by native panels and message displays."""

from agent_comms.ui_model.surface_providers.run_output import RunOutputProvider
from agent_comms.ui_model.surface_providers.team_board import TeamBoardProvider
from agent_comms.ui_model.team_board_surface import TeamBoardCutSurface
from live_surfaces.terminal.ansi import TerminalState
from live_surfaces.viewport import BoundedSurfaceViewport
from metaclass_registry.mro_dispatch import handles

from toad.client.application import ClientApplication
from toad.client.connection import CoordinationAccess
from toad.client.run_output import TerminalOutputReader
from toad.client.subscribers import CoreObserverDispatch
from toad.client.team_board import TeamHudChanged
from toad.client.view_settings import SettingsReading, ViewSettingsOwner
from toad.core.events import TeamHudFailed


class CoordinationReading:
    """Read the connection from the application that owns this scope."""

    app: ClientApplication

    @property
    def coordination(self) -> CoordinationAccess:
        return self.app.coordination_access


class ConfiguredSurfaceReader(BoundedSurfaceViewport, SettingsReading):
    """Borrow the view's configuration and the shared bounded viewport."""

    def __init__(self, *args, scope: ViewSettingsOwner) -> None:
        self.configuration_scope = scope
        super().__init__(*args)

    @property
    def app(self) -> ClientApplication:
        return self.configuration_scope.app

    @property
    def max_rows(self) -> int:
        return self.settings.ui.surfaces.rows


class RunOutputReader(TerminalOutputReader, ConfiguredSurfaceReader):
    """Borrow Core output without owning the execution."""

    surface: TerminalState

    def __init__(self, *args, scope: ViewSettingsOwner, provider: RunOutputProvider) -> None:
        super().__init__(*args, scope=scope)
        self.app.coordination_access.follow_run_output(self, provider.run)

    def output_unreadable(self, error: Exception) -> None:
        self.app.show_error(error, title="Terminal output unavailable")

    def retire(self) -> None:
        self.app.coordination_access.leave_run_output(self)
        super().retire()


class TeamBoardReader(CoreObserverDispatch, CoordinationReading, ConfiguredSurfaceReader):
    """Follow the selected Core board on the borrowed reader lifetime."""

    surface: TeamBoardCutSurface

    def __init__(self, *args, scope: ViewSettingsOwner, provider: TeamBoardProvider) -> None:
        self.provider = provider
        super().__init__(*args, scope=scope)
        self.observe_core(self.coordination.events)
        self.coordination.show_team(self, True, provider.selection)

    @handles(TeamHudChanged)
    def present_board(self, event: TeamHudChanged) -> None:
        selected = event.cut.selected(self.provider.selection)
        if selected.changed or not self.surface.record.huds:
            self.surface.replace_record(selected)

    @handles(TeamHudFailed)
    def board_failed(self, event: TeamHudFailed) -> None:
        raise event.error

    def retire(self) -> None:
        self.close_core_events()
        self.coordination.show_team(self, False, self.provider.selection)
        super().retire()
