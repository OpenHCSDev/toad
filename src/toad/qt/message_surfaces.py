"""Message providers borrow Core observations on the native document's lifetime."""

from functools import partial

from agent_comms.messaging.surface_provider import CommsSurfaceProvider
from agent_comms.team.team_hud import TeamBoardCut
from agent_comms.ui_model.surface_providers.run_output import RunOutputProvider
from agent_comms.ui_model.surface_providers.team_board import TeamBoardProvider
from agent_comms.ui_model.team_board_surface import TeamBoardCutSurface
from live_surfaces.viewport import BoundedSurfaceViewport
from metaclass_registry.mro_dispatch import handles
from PySide6.QtGui import QFontMetrics
from rich.style import Style
from ui_theme.scheme import BackgroundColour

from toad.client.run_output import TerminalOutputReader
from toad.client.team_board import TeamHudChanged
from toad.client.view_settings import SettingsReading, ViewSettingsOwner
from toad.core.events import TeamHudFailed
from toad.core.projection import MroProjection
from toad.qt.core_events import QtCoreObserver
from toad.qt.lines import QtLineRenderer
from toad.qt.surface_document import QtSurfaceDocument, QtSurfaceObject


class QtInlineSurfaceObject(BoundedSurfaceViewport, SettingsReading, QtSurfaceObject):
    """Every message reader borrows its own view's configuration and client context."""

    def __init__(self, *args, scope: ViewSettingsOwner) -> None:
        self.configuration_scope = scope
        super().__init__(*args)

    @property
    def app(self):
        return self.configuration_scope.app

    @property
    def max_rows(self) -> int:
        return self.settings.ui.surfaces.rows


class QtTeamBoardObject(QtCoreObserver, QtInlineSurfaceObject):
    """One document reader follows the same observation as the separate team page."""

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


class QtRunOutputObject(TerminalOutputReader, QtInlineSurfaceObject):
    """A document reader borrows Core's log and the shared terminal interpreter."""

    def __init__(self, *args, scope: ViewSettingsOwner, provider: RunOutputProvider) -> None:
        super().__init__(*args, scope=scope)
        self.app.coordination_access.follow_run_output(self, provider.run)

    def output_unreadable(self, error: Exception) -> None:
        self.app.show_error(error, title="Terminal output unavailable")

    def retire(self) -> None:
        self.app.coordination_access.leave_run_output(self)
        super().retire()


class QtMessageDocument(QtSurfaceDocument, MroProjection[QtSurfaceObject]):
    """The history's document opens typed providers through its actual client."""

    def __init__(self, scope: ViewSettingsOwner, renderer: QtLineRenderer) -> None:
        super().__init__()
        self.scope = scope
        self.renderer = renderer

    def append_provider(self, provider: CommsSurfaceProvider) -> QtSurfaceObject:
        return self.project_value(provider)

    @property
    def surface_width(self) -> int:
        metrics = QFontMetrics(self.defaultFont(), self.documentLayout().paintDevice())
        return max(1, int((self.textWidth() - 2 * self.documentMargin()) /
                          max(1, metrics.horizontalAdvance("0"))))

    @property
    def surface_padding(self) -> Style:
        return Style(bgcolor=BackgroundColour.rgb(self.renderer.scheme).hex)

    @handles(RunOutputProvider)
    def run_output(self, provider: RunOutputProvider) -> QtSurfaceObject:
        surface = provider.open(
            self.scope.app.project_dir, width=self.surface_width, padding_style=self.surface_padding,
        )
        return self.append_surface(
            surface, self.renderer,
            reader_factory=partial(QtRunOutputObject, scope=self.scope, provider=provider),
        )

    @handles(TeamBoardProvider)
    def team_board(self, provider: TeamBoardProvider) -> QtSurfaceObject:
        surface = TeamBoardCutSurface(
            TeamBoardCut(), width=self.surface_width, padding_style=self.surface_padding,
        )
        return self.append_rich_surface(
            surface, self.renderer,
            reader_factory=partial(QtTeamBoardObject, scope=self.scope, provider=provider),
        )
