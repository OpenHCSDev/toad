"""One app-owned placement policy for independently movable sidebar surfaces."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from typing import ClassVar

from metaclass_registry import AbstractHooksMeta
from metaclass_registry.declared_family import DeclaredFamily
from toad.geometry import Offset, Region, Size, Spacing
from toad.sidebar_arrangement import SidebarLayout, SidebarShift
from ui_theme.scheme import (
    BlockCursorBackgroundColour,
    BlockCursorForegroundColour,
    ForegroundColour,
    MutedColour,
    SidebarToneColour,
    ThemeColour,
)

from toad.client.theme_tones import SidebarToggleToneColour

from toad.sidebar_placement import (
    SidebarEdge,
    SidebarGeometry,
    SidebarPlacement,
)
from toad.pointer_gesture import GestureControl


class PlacementControl(metaclass=AbstractHooksMeta):
    """One sidebar placement control as a frontend draws it — a Textual Static, a Qt button.
    It holds the action it stands for, and the SidebarPlacementAction family presents it
    through these three calls, so an arrow or Float reads the same whichever toolkit holds it."""

    action: SidebarPlacementAction

    @abstractmethod
    def set_shown(self, shown: bool) -> None:
        """Show or hide the control."""

    @abstractmethod
    def set_label(self, label: str) -> None:
        """The control's text."""

    @abstractmethod
    def set_tooltip(self, tooltip: str) -> None:
        """The control's hover text."""


class SidebarPlacementAction(DeclaredFamily, affix="SidebarPlacementAction"):
    classes = ""

    @property
    @abstractmethod
    def label(self) -> str: ...

    @property
    def name(self) -> str:
        return self.declared_name

    @classmethod
    def offered(cls) -> Iterator[SidebarPlacementAction]:
        yield cls()

    @abstractmethod
    def apply(self, layout: SidebarLayout, identity: type[SidebarPlacement]) -> None: ...

    @abstractmethod
    def present(self, control: PlacementControl, placement: SidebarPlacement,
                directions: dict[type[SidebarEdge], SidebarShift]) -> None: ...


@dataclass(frozen=True)
class DirectionalSidebarPlacementAction(SidebarPlacementAction):
    direction: type[SidebarEdge]
    classes = "-direction"

    @property
    def name(self) -> str:
        return self.direction.declared_name

    @property
    def label(self) -> str:
        return self.direction.symbol

    @classmethod
    def offered(cls) -> Iterator[SidebarPlacementAction]:
        for edge in SidebarEdge.members_with(SidebarEdge):
            yield cls(edge)

    def apply(self, layout: SidebarLayout, identity: type[SidebarPlacement]) -> None:
        layout.shift(identity, self.direction)

    def present(self, control: PlacementControl, placement: SidebarPlacement,
                directions: dict[type[SidebarEdge], SidebarShift]) -> None:
        action = directions[self.direction]
        control.set_shown(action.available)
        control.set_tooltip(action.tooltip(self.direction))


class FloatSidebarPlacementAction(SidebarPlacementAction):
    @property
    def label(self) -> str:
        return "Float"

    def apply(self, layout: SidebarLayout, identity: type[SidebarPlacement]) -> None:
        layout.float_mode(identity)

    def present(self, control: PlacementControl, placement: SidebarPlacement,
                directions: dict[type[SidebarEdge], SidebarShift]) -> None:
        control.set_label("Push" if placement.floating else "Float")
        control.set_tooltip("Push conversation text" if placement.floating
                            else "Float over conversation text")


class SidebarControlsOwner:
    """A sidebar's pane shows one placement control per SidebarPlacementAction. The Textual
    sidebar and the Qt pane both inherit this: both build their controls from the one family
    and present them from the one layout, so their arrows and Float cannot drift apart. The
    frontend owns the control widgets (Textual mounts and queries them, Qt keeps a list); this
    owns only which actions exist and how the family draws each."""

    @staticmethod
    def placement_actions() -> Iterator[SidebarPlacementAction]:
        """Every placement control a sidebar offers, in the family's order."""
        for kind in SidebarPlacementAction.members_with(SidebarPlacementAction):
            yield from kind.offered()

    @staticmethod
    def present_placement_controls(controls: Iterator[PlacementControl], layout: SidebarLayout,
                                   identity: type[SidebarPlacement]) -> None:
        """Draw each control from the one layout: the same placement and the same directions
        decide each arrow's reach and Float's label for both frontends."""
        placement = layout.get(identity)
        directions = layout.directions(identity)
        for control in controls:
            control.action.present(control, placement, directions)


class SidebarSurface(SidebarControlsOwner, metaclass=AbstractHooksMeta):
    """One sidebar as a frontend presents it: Textual's SideBar and Qt's QtSideBar both
    inherit this. A surface names its placement role, surface/text colour roles, and whether
    it is folded to its toggle; the chrome arrangement reads only placement and collapsed to
    place it, and the surface's own parts (toggle strip, resize handle, content) sit where
    its edge's owners put them."""

    tone: ClassVar[type[ThemeColour]] = SidebarToneColour
    foreground_colour: ClassVar[type[ThemeColour]] = ForegroundColour

    @property
    @abstractmethod
    def placement_identity(self) -> type[SidebarPlacement]:
        """The placement role this surface draws."""

    @property
    @abstractmethod
    def collapsed(self) -> bool:
        """The frontend's retained fold intent, before compact presentation."""

    @property
    @abstractmethod
    def sidebar_layout(self) -> SidebarLayout:
        """The one placement owner this surface's controls write."""

    @property
    @abstractmethod
    def client(self):
        """The application whose settings keep this surface's arrangement."""

    @abstractmethod
    def lay_out(self) -> None:
        """Lay the workspace out again from the layout's placements."""

    def arranged(self) -> None:
        """The placement changed: the workspace is laid out again, and the arrangement is
        kept in the settings file now, for the next start of any frontend."""
        self.lay_out()
        self.client.keep_settings()

    @property
    def shown_collapsed(self) -> bool:
        """Whether this viewport shows the pane's strip rather than its retained content."""
        return self.sidebar_layout.shown_collapsed(self.placement_identity, self.collapsed)

    @property
    def resizable(self) -> bool:
        return not self.holds_alone and self.sidebar_layout.presentation.resizable(self.placement_identity)

    @abstractmethod
    def present(self) -> None:
        """Project the resolved fold and controls into this frontend's retained widgets."""

    @abstractmethod
    def show_controls(self, shown: bool) -> None:
        """Apply visibility of the extent slider and placement actions in this toolkit."""

    def toggle_controls(self) -> None:
        """Show or hide the extent slider and placement actions."""
        self.controls_wanted = not self.controls_wanted
        self.show_controls(self.controls_wanted and self.resizable)

    def reveal_or_toggle_controls(self) -> None:
        """Hold or right-click on the bar toggle: if folded, open the bar with its
        placement/extent settings visible; if open, toggle those settings."""
        if self.shown_collapsed:
            self.controls_wanted = True
            self.fold(False)
            self.show_controls(self.resizable)
        else:
            self.toggle_controls()

    @abstractmethod
    def store_collapsed(self, value: bool) -> None:
        """Write only a reader's deliberate fold through the frontend's settings owner."""

    def fold(self, collapsed: bool) -> None:
        """Keep this pane's requested fold without changing another pane."""
        self.store_collapsed(collapsed)
        self.lay_out()

    def toggle_pane(self) -> None:
        """A click on the strip: open a folded pane, fold an open one."""
        self.fold(not self.shown_collapsed)

    controls_wanted = False
    """Whether the reader shows the extent slider and placement actions (`toggle_controls`);
    start hidden — a 1-second hold on the bar reveals them. They stay hidden while the
    surface holds the window alone."""

    @property
    def holds_alone(self) -> bool:
        """This surface takes the whole window (`SidebarLayout.holds_alone`)."""
        return self.sidebar_layout.holds_alone(self.placement_identity)

    def content_padding(self) -> Spacing:
        """The room the content leaves its strip and grip: none while it holds the window."""
        return Spacing() if self.holds_alone else self.placement.side.content_padding()

    @property
    def placement(self) -> SidebarPlacement:
        return self.sidebar_layout.get(self.placement_identity)

    def resize_to(self, percentage: int) -> None:
        """The extent slider or resize handle asks for a new extent."""
        if self.resizable and self.sidebar_layout.resize(self.placement_identity, percentage):
            self.arranged()

    def apply_placement_action(self, action: SidebarPlacementAction) -> None:
        """An arrow or Float pressed: the action applies to the one layout."""
        action.apply(self.sidebar_layout, self.placement_identity)
        self.arranged()

    def present_extent_track(self, track: SidebarExtentTrack) -> None:
        """The extent slider reads this placement's extent, reversed on a trailing edge."""
        placement = self.placement
        track.reversed = placement.side.sign < 0
        track.set_range(track.floor, SidebarLayout.maximum_percent, placement.extent_percent)

    def extent_dragged(self, percent: int) -> None:
        """A grip or the extent slider is held at ``percent``. Below the fold threshold the
        pane keeps its smallest extent (it folds when released there); from it upward the
        pane opens if folded and takes the extent when resizable. One rule for every grip
        on every frontend. A hold only lays the bars out: nothing reaches the settings until
        it ends."""
        if percent >= SidebarLayout.fold_percent:
            if self.shown_collapsed:
                self.fold(False)
                return
            if self.resizable and self.sidebar_layout.hold(self.placement_identity, percent):
                self.lay_out()

    def extent_released(self, percent: int, restore: int) -> None:
        """The hold ends at ``percent``. Kept, the held extent is written once and the
        conversation takes its new room. Released below the fold threshold the pane folds
        instead, and keeps ``restore``, what it had before this hold, so a click on the strip
        reopens it there."""
        layout = self.sidebar_layout
        if not self.resizable:
            layout.drop_held()
            if percent < SidebarLayout.fold_percent and not self.shown_collapsed:
                self.fold(True)
                self.client.keep_settings()
            return
        if percent >= SidebarLayout.fold_percent:
            if layout.keep_held():
                self.arranged()
            return
        layout.drop_held()
        layout.resize(self.placement_identity, restore)
        if self.shown_collapsed:
            self.arranged()
        else:
            self.fold(True)
            self.client.keep_settings()

    def dragged_percent(self, start_percent: int, delta: Offset, viewport_extent: int) -> int:
        """The extent a resize-handle drag of ``delta`` asks for, from ``start_percent``,
        across a workspace ``viewport_extent`` long on the placement's axis."""
        edge = self.placement.side
        return start_percent + round(100 * edge.sign * edge.coordinate(delta) / max(1, viewport_extent))

    def surface_parts(self, size: Size, *, folded: bool | None = None) -> SurfaceParts:
        """Where this surface's toggle strip, resize handle and content go inside its own
        region, in cells. When folded, the toggle occupies the full region (so a narrow
        folded strip beside an open band fills the band's height). When open, both strip
        and handle sit on the conversation-facing side. Passing ``folded=False`` lets a
        closing slide keep the opened layout while it moves out of view."""
        is_folded = self.shown_collapsed if folded is None else folded
        edge = self.placement.side
        inner = edge.opposite()
        cross = size.width
        toggle = (Region(0, 0, size.width, size.height) if is_folded
                  else inner.region(size, SidebarGeometry(0, edge.collapsed_extent, 0, cross), Spacing()))
        handle = inner.region(size, SidebarGeometry(edge.collapsed_extent, 1, 0, cross), Spacing())
        content = Region(0, 0, size.width, size.height).shrink(self.content_padding())
        return SurfaceParts(toggle, handle, content)


class SidebarResizeGrip(GestureControl, metaclass=AbstractHooksMeta):
    """The line between a sidebar's content and its toggle strip: Textual's
    `SidebarResizeHandle` and Qt's `QtSidebarResizeHandle` both inherit this. A drag resizes
    the sidebar from the extent it had when the drag began; a press without a drag shows or
    hides the slider and placement actions.

    It is the control the shared pointer gesture drives: a frontend's leaf only says where
    its press was (`begin_grip`) and feeds the gesture its native events."""

    grip_tooltip = "Drag to resize; drag to the edge to fold"

    @property
    @abstractmethod
    def grip_surface(self) -> SidebarSurface:
        """The sidebar this grip resizes."""

    @abstractmethod
    def grip_viewport_extent(self) -> int:
        """The workspace's length on the sidebar's axis, in the units drags arrive in."""

    def begin_grip(self, origin: Offset) -> None:
        """A press at `origin`: the pane's extent now is what a fold on release restores. A
        folded pane is held from nothing, so dragging its strip outward opens it as far as the
        pointer goes."""
        surface = self.grip_surface
        self._grip_origin = origin
        self._grip_restore = surface.placement.extent_percent
        self._grip_start = 0 if surface.shown_collapsed else self._grip_restore
        self._grip_percent = self._grip_start

    def drag_grip(self, delta: Offset) -> None:
        surface = self.grip_surface
        self._grip_percent = surface.dragged_percent(self._grip_start, delta, self.grip_viewport_extent())
        surface.extent_dragged(self._grip_percent)

    def end_grip(self) -> None:
        """A drag let go: released at the wall the pane folds and keeps its pre-drag extent."""
        self.grip_surface.extent_released(self._grip_percent, self._grip_restore)

    def drag_to(self, position: Offset) -> None:
        self.drag_grip(position - self._grip_origin)

    def dragged(self) -> None:
        self.end_grip()

    def clicked(self) -> None:
        self.grip_clicked()

    def grip_clicked(self) -> None:
        self.grip_surface.toggle_controls()


class SidebarFoldGrip(SidebarResizeGrip):
    """The pane's strip, as both frontends' toggles inherit it: a drag resizes exactly as the
    resize handle does (opening a folded pane, folding at the wall), and a click without a
    drag opens or folds the pane."""

    grip_tooltip = "Click to show or hide; drag to resize"

    def grip_clicked(self) -> None:
        self.grip_surface.toggle_pane()


@dataclass(frozen=True, slots=True)
class SurfaceParts:
    toggle: Region
    handle: Region
    content: Region


class SidebarToggleFace(SidebarFoldGrip, metaclass=AbstractHooksMeta):
    """A sidebar's toggle strip as a frontend draws it — Textual's SideBarToggle, Qt's
    QtSideBarToggle. The edge owns the strip's text (its arrows around the heading); this
    base also declares the resting and hover colour roles once for both frontends."""

    background_tone: ClassVar[type[ThemeColour]] = SidebarToggleToneColour
    foreground_colour: ClassVar[type[ThemeColour]] = MutedColour
    hover_background_colour: ClassVar[type[ThemeColour]] = BlockCursorBackgroundColour
    hover_foreground_colour: ClassVar[type[ThemeColour]] = BlockCursorForegroundColour

    @abstractmethod
    def show_toggle(self, text: str, tooltip: str) -> None:
        """Draw the strip's text and hover text."""

    def present_toggle(self, collapsed: bool, edge: type[SidebarEdge], face: type[SidebarEdge],
                       heading: str) -> None:
        self.show_toggle(edge.toggle_text(collapsed, heading, face),
                         "Expand sidebar" if collapsed else "Collapse sidebar")


class SidebarExtentTrack:
    """The extent slider's value and the track it draws: Textual's SidebarSlider and Qt's
    QtSidebarSlider both inherit it, so the percentage, the thumb's cell and the value a
    pointer at one cell picks are owned once. A trailing-edge sidebar reverses the track so
    its thumb moves the way its wall-facing edge does."""

    label_cells = 4
    # The track's wall end: held there and let go, the pane folds.
    floor = 0

    def start_track(self, minimum: int, maximum: int, value: int) -> None:
        """Each frontend's constructor calls this once beside its own widget's."""
        self.minimum = minimum
        self.maximum = maximum
        self.value = value
        self.reversed = False

    @property
    def track_tooltip(self) -> str:
        return (f"Drag or use ←/→ to resize (up to {self.maximum}% of the placement axis); "
                "let go at 0 to fold")

    def set_range(self, minimum: int, maximum: int, value: int) -> None:
        self.minimum, self.maximum = minimum, max(minimum, maximum)
        self.value = max(self.minimum, min(self.maximum, value))

    def track_text(self, width: int) -> str:
        """The track ``width`` cells wide: the percentage, then a line with the thumb."""
        label = f"{self.value:2d}%"
        track = max(1, width - len(label) - 1)
        ratio = (self.value - self.minimum) / max(1, self.maximum - self.minimum)
        if self.reversed:
            ratio = 1 - ratio
        thumb = round(ratio * (track - 1))
        line = "".join("●" if index == thumb else "─" for index in range(track))
        return f"{line} {label}" if self.reversed else f"{label} {line}"

    def value_at(self, x: int, width: int, reverse: bool) -> int:
        """The value a pointer ``x`` cells into a ``width``-cell track picks."""
        label_width = 0 if reverse else self.label_cells
        track = max(1, width - self.label_cells)
        ratio = max(0.0, min(1.0, (x - label_width) / max(1, track - 1)))
        if reverse:
            ratio = 1 - ratio
        return round(self.minimum + ratio * (self.maximum - self.minimum))

    def begin_track(self, surface: SidebarSurface) -> None:
        """A press on the track: the extent now is what a fold on release restores."""
        self._track_restore = surface.placement.extent_percent

    def track_moved(self, surface: SidebarSurface, value: int) -> None:
        if value != self.value:
            self.value = value
            surface.extent_dragged(value)

    def track_released(self, surface: SidebarSurface) -> None:
        surface.extent_released(self.value, self._track_restore)

    def stepped(self, direction: int) -> int:
        if self.reversed:
            direction = -direction
        return max(self.minimum, min(self.maximum, self.value + direction))


@dataclass(frozen=True, slots=True)
class ChromeArrangement[Bar]:
    content: Region
    """The conversation's region: the viewport less every pushing sidebar's gutter."""
    gutter: Spacing
    bars: dict[Bar, Region]
    """Each presented sidebar's region; a floating one overlays the content."""


class SidebarChromeArrangement[Bar: SidebarSurface](ABC):
    """Where the conversation and each presented sidebar go in one viewport, in cells. Textual's
    WorkspaceChrome and Qt's QtWorkspaceChrome both inherit this, so at any viewport the two
    frontends dock, push and float the same sidebars in the same regions: the one
    SidebarLayout resolves them."""

    @property
    @abstractmethod
    def sidebar_layout(self) -> SidebarLayout: ...

    @abstractmethod
    def presented_sidebars(self) -> tuple[Bar, ...]: ...

    def arrange_chrome(self, viewport: Size) -> ChromeArrangement[Bar]:
        bars = self.presented_sidebars()
        layout = self.sidebar_layout
        # No tab shown: the sole bar is the whole window and nothing else is placed.
        for bar in bars:
            if layout.holds_alone(bar.placement_identity):
                bar.present()
                return ChromeArrangement(Region(viewport.width, 0, 0, viewport.height),
                                         Spacing(left=viewport.width),
                                         {bar: Region(0, 0, viewport.width, viewport.height)})
        collapsed = {bar.placement_identity: bar.collapsed for bar in bars}
        resolved = layout.resolve(viewport, collapsed)
        # While a grip holds an extent the bars follow it, but the conversation keeps the room
        # the kept arrangement gives it: it is laid out (its rows measured) once, on release.
        gutter = layout.resolve(viewport, collapsed, resting=True).gutter if layout.holding else resolved.gutter
        for bar in bars:
            bar.present()
        content = Region(gutter.left, gutter.top, max(0, viewport.width - gutter.width),
                         max(0, viewport.height - gutter.height))
        return ChromeArrangement(content, gutter,
                                 {bar: resolved.bars[bar.placement_identity] for bar in bars})
