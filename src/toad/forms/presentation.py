"""Native form geometry and paint, supplied directly to Textual's owners."""
from __future__ import annotations

from abc import abstractmethod

from textual.color import Color, TRANSPARENT
from textual.css._style_properties import Edges
from textual.css.scalar import Scalar, Unit
from textual.geometry import Spacing
from textual.layouts.horizontal import HorizontalLayout
from textual.view import (
    AUTO,
    BoxView,
    FocusWithin,
)
from textual.widgets._select import SelectCurrent
from textual.widgets import Input
from toad.follows_theme import FollowsTheme
from toad.screens.modal import DismissibleScreen
from toad.widget_view import CenteredView
from toad.window_presentation import BesideApp, FillsApp, WindowPresentation
from toad.widgets.checkbox import Checkbox
from ui_theme.scheme import BackgroundColour, ErrorColour, ForegroundColour, PrimaryColour, SurfaceColour


class FramedControl(FocusWithin, BoxView):
    height = Scalar.from_number(3)
    padding = Spacing(0, 2, 0, 2)
    horizontal_scrollbar_size = 0

    @property
    def control_focused(self) -> bool:
        return self.has_focus or self.has_focus_within

    @property
    def border_colour(self) -> Color:
        return (self.app.colours.colour(PrimaryColour) if self.control_focused
                else Color(0, 0, 0, 0.2))

    @property
    def border(self) -> Edges:
        return Edges(*(("tall", self.border_colour),) * 4)

    @property
    def background_tint(self) -> Color:
        return (self.app.colours.colour(ForegroundColour).multiply_alpha(0.05)
                if self.control_focused else TRANSPARENT)

    @property
    def paint_background(self) -> Color:
        return self.app.colours.colour(SurfaceColour)


class FormInput(FramedControl, Input):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.listen(Input.Changed, self.validation_changed)

    def validation_changed(self, message: Input.Changed) -> None:
        self.refresh_paint()

    @property
    def border_colour(self) -> Color:
        return (super().border_colour if self.is_valid else
                self.app.colours.colour(ErrorColour).multiply_alpha(0.6))


class FormCheckbox(FramedControl, Checkbox):
    width = AUTO
    padding = Spacing(0, 1, 0, 1)


class FormSelectCurrent(FramedControl, SelectCurrent):
    """The existing Select owns interaction; its current-value child owns its frame."""

    DEFAULT_LAYOUT = HorizontalLayout
    height = AUTO

    @property
    def control_focused(self) -> bool:
        return self.parent.has_focus or self.parent.has_focus_within


class FormModal[Result](FollowsTheme, CenteredView, DismissibleScreen[Result]):
    """Shared native modal presentation and theme invalidation lifecycle.

    The form package knows no app key bindings: an app's own modal mixes in beside it.
    """

    @property
    def paint_background(self) -> Color:
        return self.app.colours.colour(BackgroundColour).multiply_alpha(0.6)

    def theme_changed(self) -> None:
        # A theme changes the entire visible modal, not each offscreen field.
        self.refresh()


class PanelPresentation(WindowPresentation):
    """How Textual lays a panel over the app for one screen width class: its width."""

    @classmethod
    @abstractmethod
    def panel_width(cls) -> Scalar | None:
        """The panel's width, or None to take the screen's whole width."""


class FilledPanel(PanelPresentation, FillsApp):
    """A narrow terminal's panel: the whole screen, as Qt's window fills a phone's app window."""

    @classmethod
    def panel_width(cls) -> Scalar | None:
        return None


class SidePanel(PanelPresentation, BesideApp):
    """A wide terminal's panel: half the screen, its right side, the conversation still in view."""

    @classmethod
    def panel_width(cls) -> Scalar | None:
        return Scalar(50, Unit.PERCENT, Unit.WIDTH)
