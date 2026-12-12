"""Message providers borrow Core observations on the native document's lifetime."""

from functools import partial

from agent_comms.messaging.surface_provider import CommsSurfaceProvider
from agent_comms.team.team_hud import TeamBoardCut
from agent_comms.ui_model.surface_providers.run_output import RunOutputProvider
from agent_comms.ui_model.surface_providers.team_board import TeamBoardProvider
from agent_comms.ui_model.team_board_surface import TeamBoardCutSurface
from metaclass_registry.mro_dispatch import handles
from PySide6.QtGui import QFontMetrics
from rich.style import Style
from ui_theme.scheme import BackgroundColour

from toad.client.message_surfaces import (
    MessageRunOutputReader,
    MessageSurfaceReader,
    MessageTeamBoardReader,
)
from toad.client.view_settings import ViewSettingsOwner
from toad.core.projection import MroProjection
from toad.qt.core_events import QtCoreObserver
from toad.qt.lines import QtLineRenderer
from toad.qt.surface_document import QtSurfaceDocument, QtSurfaceObject


class QtInlineSurfaceObject(MessageSurfaceReader, QtSurfaceObject):
    """A scoped reader rendered by the native document."""


class QtTeamBoardObject(MessageTeamBoardReader, QtCoreObserver, QtInlineSurfaceObject):
    """Follow the selected board through Qt's native event delivery."""


class QtRunOutputObject(MessageRunOutputReader, QtInlineSurfaceObject):
    """Render the shared output reader in the native document."""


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
