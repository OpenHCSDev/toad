"""Global Settings screen in Textual: the shared `SettingsProperties` page pinned to `GlobalSettingsScope()`."""

from __future__ import annotations

from collections import ChainMap

from agent_comms.registry.agent_settings_wire import GlobalSettingsScope
from formbridge.key_declarations import TextEntryMode
from textual import containers
from textual.app import ComposeResult
from textual.color import Color
from textual.geometry import Spacing
from textual.view import WidgetView

from toad.configured_view import SettingsProperties
from toad.forms.form_view import ValueView
from toad.forms.presentation import FormInput, FormModal, PanelPresentation
from toad.screen_width import ScreenWidth
from toad.screens.modal import DismissibleScreen
from toad.widget_actions import DismissAction, PriorityActions, WidgetAction
from toad.widgets.footer import ToadFooter


class SettingsDrawer(WidgetView, containers.Vertical):
    """The side of the screen the settings are shown in."""

    height = None
    padding = Spacing(0, 1, 0, 1)
    paint_background = Color(0, 0, 0, 0.1)

    @property
    def width(self):
        return PanelPresentation.for_width(ScreenWidth(self.screen.horizontal_breakpoint)).panel_width()


class SettingsAction(WidgetAction, affix="Action"):
    """What the settings screen does on its own keys."""


class FocusSearchAction(SettingsAction):
    """Move to the settings search; hidden while the search already has focus."""

    title = "Focus search"
    keys = {TextEntryMode: ("ctrl+s",)}
    show = True

    def available(self, context: SettingsScreen) -> bool:
        return not context.search.has_focus

    def apply(self, context: SettingsScreen) -> None:
        context.search.focus()


class DiscardAction(SettingsAction):
    """Throw away the edits not yet saved."""

    title = "Discard changes"
    keys = {TextEntryMode: ("ctrl+r",)}
    show = True

    def apply(self, context: SettingsScreen) -> None:
        context.discard()


class SettingsScreen(
    PriorityActions,
    FormModal[None],
    DismissibleScreen[None],
    actions=(SettingsAction,),
    scopes={PriorityActions: (DismissAction,)},
):
    """App-level Global Settings drawer backed by the one shared `SettingsProperties` page."""

    align_horizontal = "right"
    align_vertical = "top"

    def __init__(self) -> None:
        super().__init__()
        self.settings_panel = SettingsProperties(app=self.app, scope=GlobalSettingsScope())

    def compose(self) -> ComposeResult:
        with SettingsDrawer():
            yield self.settings_panel
        yield ToadFooter()

    @property
    def search(self) -> FormInput:
        return self.settings_panel.search

    @property
    def values(self) -> ChainMap[str, ValueView]:
        """Every single-value view across every section on the page, by dotted path."""
        return self.settings_panel.values

    def discard(self) -> None:
        self.settings_panel.discard()

    def finish(self) -> None:
        self.settings_panel.finish()

    def dismiss_control(self) -> None:
        """Leave with every edit sent; the settings are saved once the screen is gone."""
        self.settings_panel.finish()
        super().dismiss_control()

