from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass

from metaclass_registry.mro_dispatch import handles
from textual import containers, events, on, widgets
from textual.css.native import NativeDeclaration, Variable
from textual.css.styles import Styles
from textual.events import Click
from textual.message import Message
from toad.client.sidebar_filter import SidebarSearchField
from toad.core.projection import MroProjection
from toad.native_style import (
    AutoHeight,
    AutoWidth,
    FillWidth,
    HiddenOverflow,
    MutedText,
    OneRow,
    PointerCursor,
    SidePadding,
)
from toad.geometry import Offset
from toad.pointer_gesture import NO_GESTURE, Gesture, GestureControl, PressedGesture
from toad.search_actions import ClearSidebarSearchAction
from toad.sidebar_arrangement import SidebarShift
from toad.sidebar_layout import (
    DirectionalSidebarPlacementAction,
    FloatSidebarPlacementAction,
    PlacementControl,
    SidebarPlacementAction,
)
from toad.sidebar_placement import SidebarEdge, SidebarPlacement
from toad.widget_actions import Activates, DeclaredWidgetActions
from toad.widgets.selection import HoverSelection


@dataclass(frozen=True)
class BarPresentation:
    side: type[SidebarEdge]
    order: int
    floating: bool
    collapsed: bool
    directions: tuple[type[SidebarShift], ...]
    leads_band: bool
    """The next bar in its band sits beside this one, so this bar carries the splitter."""
    face: type[SidebarEdge]
    """The shape its toggle takes (`SidebarLayout.toggle_face`)."""

    @classmethod
    def from_placement(
        cls,
        placement: SidebarPlacement,
        *,
        collapsed: bool,
        directions: dict[type[SidebarEdge], SidebarShift],
        leads_band: bool,
        face: type[SidebarEdge],
    ) -> BarPresentation:
        return cls(
            placement.side,
            placement.order,
            placement.floating,
            collapsed,
            tuple(type(action) for action in directions.values()),
            leads_band,
            face,
        )


class BarDisplay:
    """Whether native controls already show a requested sidebar projection."""

    def matches(self, current: PresentedBar) -> bool:
        return False

    def controls_changed(self, current: PresentedBar) -> bool:
        return True


@dataclass(frozen=True)
class PresentedBar(BarDisplay):
    presentation: BarPresentation
    extent_percent: int

    def matches(self, current: PresentedBar) -> bool:
        return self == current

    def controls_changed(self, current: PresentedBar) -> bool:
        return self.presentation != current.presentation


class CapturedDrag(GestureControl):
    """One captured pointer gesture in a terminal; controls own its coordinate mapping and
    what a click does. The gesture's states are the shared `toad.pointer_gesture` ones."""

    # Screen selection starts before MouseDown reaches the control.
    ALLOW_SELECT = False

    def __init__(self, *args, **kwargs) -> None:
        self._gesture: Gesture = NO_GESTURE
        super().__init__(*args, **kwargs)

    @abstractmethod
    def drag_start(self, position: Offset) -> None:
        """The pointer went down at ``position``, in the shared gesture's cells."""

    @staticmethod
    def _position(event: events.MouseEvent) -> Offset:
        """Where a terminal pointer event is, in the shared gesture's cells."""
        return Offset(*event.screen_offset)

    @on(events.MouseDown)
    def on_mouse_down(self, event: events.MouseDown) -> None:
        if event.button == 1:
            event.stop()
            position = self._position(event)
            self._gesture = PressedGesture(position)
            self.capture_mouse()
            self.drag_start(position)

    @on(events.MouseMove)
    def on_mouse_move(self, event: events.MouseMove) -> None:
        self._gesture.on_mouse_move(event, self)

    def can_replace_mouse_move(
        self, event: events.MouseMove, pending: events.MouseMove
    ) -> bool:
        # Both controls map the latest absolute position, not motion deltas.
        return self._gesture.holds_pointer and event.button == pending.button == 1

    @on(events.MouseUp)
    def on_mouse_up(self, event: events.MouseUp) -> None:
        if event.button == 1:
            self._gesture.handle_textual_release(event, self)

    @on(events.MouseRelease)
    def on_mouse_release(self) -> None:
        self._gesture = NO_GESTURE

    @on(Click)
    def on_captured_click(self, event: Click) -> None:
        """The captured gesture already answered this press (``clicked`` or a drag); the click
        Textual sends after it must not reach a parent, such as a folded bar that opens on click."""
        if event.button == 1:
            event.stop()


class SidebarAction(
    MutedText,
    OneRow,
    AutoWidth,
    SidePadding,
    PointerCursor,
    MroProjection[None],
    Activates,
    HoverSelection,
    PlacementControl,
    widgets.Static,
    can_focus=True,
):
    """One spatial arrow or float/push action; the action's kind owns its cell. It is the
    Textual PlacementControl the SidebarPlacementAction family presents."""

    @dataclass
    class Pressed(Message):
        action: SidebarPlacementAction

    def __init__(self, action: SidebarPlacementAction) -> None:
        super().__init__(action.label, id=f"sidebar-{action.name}")
        self.action = action

    def set_shown(self, shown: bool) -> None:
        self.display = shown

    def set_label(self, label: str) -> None:
        self.update(label, layout=False)

    def set_tooltip(self, tooltip: str) -> None:
        self.tooltip = tooltip

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.project_value(self.action)

    @handles(SidebarPlacementAction)
    def compact_cell(self, action: SidebarPlacementAction) -> None:
        """A plain action keeps its compact cell."""

    @handles(DirectionalSidebarPlacementAction)
    def direction_cell(self, action: DirectionalSidebarPlacementAction) -> None:
        self.styles.width = "1fr"
        self.styles.content_align = ("center", "middle")
        self.styles.text_style = "bold"

    @handles(FloatSidebarPlacementAction)
    def float_cell(self, action: FloatSidebarPlacementAction) -> None:
        self.styles.column_span = 2
        self.styles.width = "1fr"

    def activate(self) -> None:
        self.post_message(self.Pressed(self.action))


class SidebarSearch(SidebarSearchField, DeclaredWidgetActions, widgets.Input, actions=(ClearSidebarSearchAction,)):
    """Sidebar text filter with a declared clear action and inherited theme colour roles."""

    native_theme = (
        NativeDeclaration.of(Styles.background, Variable(SidebarSearchField.search_background_colour.name)),
        NativeDeclaration.of(Styles.color, Variable(SidebarSearchField.search_foreground_colour.name)),
    )

    def apply_native_layout(self) -> None:
        """It shares its row with the menu and arrows when its bar carries them."""
        super().apply_native_layout()
        self.styles.width = "1fr"

    @property
    def search_text(self) -> str:
        return self.value

    def show_search(self, text: str) -> None:
        self.value = text


class SidebarContentStack(containers.Vertical):
    """One padded flow for content; padding never intercepts the outer handles."""

    hit_test_transparent = True

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.layer = "sidebar-content"


class SidebarControls(AutoHeight, containers.Vertical):
    """The extent slider and placement actions under the panels."""


class SidebarLayoutActions(AutoHeight, FillWidth, HiddenOverflow, containers.Grid):
    """Placement actions, two to a row."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.grid_size_columns = 2
        self.styles.grid_columns = "1fr 1fr"
        self.styles.grid_rows = "1"
