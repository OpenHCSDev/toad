"""Fixed native workspace chrome; logical session switches never reparent it."""

from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.geometry import Offset, Region, Size, Spacing
from textual.layout import ArrangeResult, WidgetPlacement
from textual.layouts.vertical import VerticalLayout
from textual.view import (
    AUTO,
    FILL,
    WidgetView,
)
from textual.widget import Widget
from toad.sidebar_arrangement import SidebarLayout
from toad.widgets.channels_sidebar import ChannelsSidebar
from toad.widgets.session_tabs import SessionsTabs
from toad.widgets.side_bar import NavigationControlsCarrier, SideBar, TabHistoryControls
from toad.widgets.footer import ToadFooter
from toad.widgets.switch_toast import SwitchToast
from toad.client.theme_tones import WorkspaceTabTones
from toad.tone_paint import TonePaint
from toad.layout_preferences import FollowsLayoutPreferences
from toad.session_presentation import NativeSessionSurface
from toad.session_scope import SessionScope
from toad.sidebar_layout import SidebarChromeArrangement
from toad.setting_choices import NavigationCarrier, NavigationCarriers
from toad.sidebar_placement import SidebarEdge, SidebarPlacement


class WorkspaceHeader(NavigationControlsCarrier, FollowsLayoutPreferences, TonePaint, WidgetView, Horizontal):
    COMPOSITING_LAYER = True
    tone = WorkspaceTabTones.bar_tone
    width = FILL
    height = AUTO

    def apply_layout_preferences(self) -> None:
        """The navigation bar setting moves this bar above or below the conversation row."""
        self.app.settings.ui.navigation_bar.place(self, self.screen.query_one(WorkspaceBody))

    def compose(self) -> ComposeResult:

        yield self.navigation_controls
        yield SessionsTabs()


class WorkspaceBody(Horizontal):
    """The row the sidebars and the session share, between the navigation bar and the footer."""


class WorkspaceChrome(NavigationCarriers, SidebarChromeArrangement[SideBar], VerticalLayout):
    navigation: WorkspaceHeader

    @property
    def sidebar_layout(self) -> SidebarLayout:
        return self.app.sidebar_layout

    def __init__(self, app) -> None:
        self.app = app
        self.navigation = WorkspaceHeader()
        self.channels = ChannelsSidebar()
        self.footer = ToadFooter()
        self.switch_toast = SwitchToast()
        self.native = NativeSessionSurface(app)

    def presented_sidebars(self) -> tuple[SideBar, ...]:
        source = self.app.workspace_sessions.source
        return tuple(bar for bar in (self.channels, *source.sidebars())
                     if bar.presentation_visible)

    def sidebar_carrier(self, placement: type[SidebarPlacement]) -> NavigationCarrier:
        return next((bar for bar in self.presented_sidebars()
                     if bar.placement_identity is placement and not bar.shown_collapsed
                     and bar.panels_loaded), self.navigation)

    def toggle_sidebar(self, side: type[SidebarEdge]) -> None:
        bars = tuple(bar for bar in self.presented_sidebars()
                     if bar.placement.side is side)
        collapsed = any(not bar.shown_collapsed for bar in bars)
        for bar in bars:
            if bar.shown_collapsed != collapsed:
                bar.toggle(focus=False)

    async def prepare_navigation(self, screen) -> bool:
        """Restore the single shared Channels surface independently of tab-local panels."""
        changed = self.channels.restore_navigation()
        self.channels.schedule_hydration()
        roster = self.channels.roster
        await roster.navigation.prepare()
        screen.start_sidebar_navigation(roster)
        return changed

    def refresh_layout(self) -> None:
        """Project placement intent before retiring both native arrangements."""
        bars = self.presented_sidebars()
        for bar in bars:
            bar.present_controls()
            # Native invalidation retires this resource's parent arrangement.
            bar.refresh(repaint=False, layout=True)
    def navigation_controls(self) -> tuple[TabHistoryControls, ...]:
        """Every mounted copy of the menu and history arrows: the tab bar's, and each presented
        bar's. A session's bars live under its own screen, so a screen query would miss them;
        a copy not mounted yet places itself when it mounts."""
        return tuple(controls for controls in (
            self.navigation.navigation_controls,
            *(bar.navigation_controls for bar in self.presented_sidebars() if bar.panels_loaded))
            if controls.is_mounted)

    def arrange(
        self, parent: Widget, children: list[Widget], size: Size, greedy: bool = True
    ) -> ArrangeResult:
        """Place chrome and conversation directly in the native layout pass."""
        layout = self.sidebar_layout
        resolved = self.arrange_chrome(size)
        # Navigation follows the resolved presentation, including compact drawer switches.
        for controls in self.navigation_controls():
            controls.apply_layout_preferences()
        bars = tuple(resolved.bars)
        # A session-owned sidebar means its SessionBody clears both gutters.
        # Textual arranges one layer at a time: children is only that layer,
        # not the parent's complete set of sidebar resources.
        nested = self.channels in parent.children and any(
            bar not in parent.children for bar in bars
        )
        gutter = Spacing() if nested else Spacing(*resolved.gutter)
        placements = [
            placement._replace(
                region=placement.region + Offset(gutter.left, gutter.top),
                margin=placement.margin + gutter,
            )
            for placement in super().arrange(
                parent,
                [child for child in children if child not in bars],
                Size(max(0, size.width - gutter.width), max(0, size.height - gutter.height)),
                greedy,
            )
        ]
        order = {identity: index for index, identity in enumerate(layout.ordered())}
        for bar in bars:
            if bar in children:
                placed = resolved.bars[bar]
                geometry = Region(placed.x, placed.y, placed.width, placed.height)
                placements.append(
                    WidgetPlacement(
                        geometry.reset_offset,
                        geometry.offset,
                        Spacing(),
                        bar,
                        order[bar.placement_identity],
                        overlay=True,
                        absolute=True,
                    )
                )
        return placements

    async def select(self, view: SessionScope) -> None:
        roster = self.channels.roster
        roster.navigation.capture()
        shown = view.navigation_owner.shows_channels
        roster.set_enabled(shown)
        self.channels.display = shown
        self.footer.compact = view.footer_compact
        self.footer.call_later(self.footer.bindings_changed, view.screen)
        self.refresh_layout()
