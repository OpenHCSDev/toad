"""Fixed native workspace chrome; logical session switches never reparent it."""

from __future__ import annotations

from collections.abc import Coroutine

from metaclass_registry.mro_dispatch import handles
from rich.cells import cell_len
from rich.segment import Segment
from rich.style import Style
from textual import on
from textual._paint_state import PaintState
from textual.app import ComposeResult
from textual.containers import Horizontal
from textual.events import Mount, Show, Unmount
from textual.geometry import Offset, Region, Size, Spacing
from textual.layout import ArrangeResult, WidgetPlacement
from textual.layouts.vertical import VerticalLayout
from textual.renderables.digits import DIGITS, DIGITS3X3
from textual.screen import Screen
from textual.strip import Strip
from textual.view import (
    AUTO,
    FILL,
    WidgetView,
)
from textual.widget import Widget
from toad.client.switch_toast import (
    TAB_TOAST,
    SwitchToastCard,
    TabSwitchToast,
    ToastRun,
)
from toad.core import events as core_events
from toad.core_event_carrier import CoreEventWidget
from toad.frame_presentation import AnimationEffects
from toad.native_style import ScreenOverlay
from toad.screens.session_view import SessionView
from toad.sidebar_arrangement import SidebarLayout
from toad.widgets.channels_sidebar import ChannelsSidebar
from toad.widgets.conversation import Conversation
from toad.widgets.session_tabs import SessionsTabs
from toad.widgets.side_bar import NavigationControlsCarrier, SideBar, TabHistoryControls
from toad.widgets.footer import ToadFooter
from toad.client.theme_tones import WorkspaceTabTones
from toad.tone_paint import TonePaint
from toad.layout_preferences import FollowsLayoutPreferences
from toad.session_presentation import NativeSessionSurface
from toad.session_scope import SessionScope
from toad.sidebar_layout import SidebarChromeArrangement
from toad.setting_choices import NavigationCarrier, NavigationCarriers
from toad.sidebar_placement import SidebarEdge, SidebarPlacement
from ui_theme.effects import Amount


Glyph = tuple[str, str, str]


def _textual_glyphs() -> dict[str, Glyph]:
    """Textual's glyphs, each padded to its three-cell width."""
    return {
        character: tuple(row.ljust(3) for row in DIGITS3X3[index * 3 : index * 3 + 3])  # type: ignore[misc]
        for index, character in enumerate(DIGITS)
    }


_LARGE_TEXT_HEIGHT = 3


_LARGE_TEXT_GLYPHS: dict[str, Glyph] = {
    **_textual_glyphs(),
    "G": ("╭─╴", "│╶╮", "╰─╯"),
    "H": ("╷ ╷", "├─┤", "╵ ╵"),
    "I": ("╶┬╴", " │ ", "╶┴╴"),
    "J": ("  ╷", "  │", "╰─╯"),
    "K": ("╷╭╯", "├┤ ", "╵╰╮"),
    "L": ("╷  ", "│  ", "╰─╴"),
    "M": ("╭┬╮", "│││", "╵╵╵"),
    "N": ("╭─╮", "│ │", "╵ ╵"),
    "O": ("╭─╮", "│ │", "╰─╯"),
    "P": ("┌─╮", "├─╯", "╵  "),
    "Q": ("╭─╮", "│ │", "╰─╳"),
    "R": ("┌─╮", "├┬╯", "╵╰╴"),
    "S": ("╭─╴", "╰─╮", "╶─╯"),
    "T": ("╶┬╴", " │ ", " ╵ "),
    "U": ("╷ ╷", "│ │", "╰─╯"),
    "V": ("╷ ╷", "╲ ╱", " ╹ "),
    "W": ("╷ ╷", "│││", "╰┴╯"),
    "X": ("╲ ╱", " ╳ ", "╱ ╲"),
    "Y": ("╷ ╷", "╰┬╯", " ╵ "),
    "Z": ("╶─╮", " ╱ ", "╰─╴"),
    ".": (" ", " ", "•"),
    "·": (" ", "•", " "),
    "_": ("   ", "   ", "───"),
    "/": ("  ╱", " ╱ ", "╱  "),
    "#": ("╪╪", "╪╪", "  "),
}


def _large_text_rows(text: str) -> tuple[str, ...]:
    glyphs = [
        _LARGE_TEXT_GLYPHS.get(
            character.upper(),
            (" " * cell_len(character), character, " " * cell_len(character)),
        )
        for character in text
    ]
    return tuple(" ".join(glyph[row] for glyph in glyphs) for row in range(_LARGE_TEXT_HEIGHT))


class SwitchToast(TabSwitchToast, ScreenOverlay, AnimationEffects[Amount], CoreEventWidget):
    """The chosen tab's name, so the reader sees where they landed without finding the tab.

    It never takes focus or pointer input: clicks pass to what is under it.
    A new choice while it shows replaces its name and restarts its swell.
    It is centred over the scrolling message viewport of the shown session,
    not the terminal: sidebars, header, footer and prompt are outside it.
    It waits for that session's messages to be ready, then shows only if the
    session is still the one shown; nothing about a choice outlives it.
    It is laid out only when it appears, when a layout moves that viewport
    while it shows, and when it ends; every frame between repaints its own
    few rows.
    """

    can_focus = False
    hit_test_transparent = True
    # Cells around the name, inside the frame.
    MARGIN = (1, 6)

    def __init__(self) -> None:
        super().__init__()
        self.card: SwitchToastCard | None = None
        # Styled rows laid out by `SwitchToastLayout.terminal_rows`.
        self.rows: tuple[tuple[ToastRun, ...], ...] = ()
        # The message viewport it was last fitted to, and where it sits in it, in screen cells.
        self.area = self.placed = Region()
        # The session whose messages it was last shown over.
        self.over: tuple[SessionView, ...] = ()
        self.display = False

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.position = "absolute"

    @on(Mount)
    def on_mount(self) -> None:
        self.observe_core(self.app.events)
        self._layout_screen = self.screen
        self._layout_screen.screen_layout_refresh_signal.subscribe(self, self.refit)

    @on(Unmount)
    def on_unmount(self) -> None:
        self._layout_screen.screen_layout_refresh_signal.unsubscribe(self)

    def toast_view_shown(self, view: object) -> bool:
        return self.app.workspace_sessions.source.shown(view)

    def schedule_toast_wait(self, coroutine: Coroutine[object, object, None]) -> None:
        self.run_worker(coroutine, group="switch-toast", exclusive=True, exit_on_error=False)

    def show_toast_for(self, view: SessionView, card: SwitchToastCard) -> None:
        for area in self.viewport(view)[:1]:
            self.over = (view,)
            self.present(card, area)

    @handles(core_events.SessionSelected)
    def session_selected(self, event: core_events.SessionSelected) -> None:
        """Every choice retires the name over the departing view; a workspace session (DM or
        channel) names itself once its messages are ready. The store has no session view."""
        self.handle_session_selected(event.mode_name)

    @classmethod
    def framed(cls, name_width: int, name_rows: int) -> tuple[int, int]:
        """The toast's size around a name of that many cells and rows: its margin, then its frame."""
        rows, columns = cls.MARGIN
        return name_width + 2 * columns + 2, name_rows + 2 * rows + 2

    @staticmethod
    def room(area: Region) -> int:
        """The widest the toast may be in a viewport: the viewport less a margin each side."""
        return max(0, area.width - 4)

    @classmethod
    def holds(cls, area: Region, name_width: int, name_rows: int) -> bool:
        """Whether that viewport contains the framed name whole."""
        width, height = cls.framed(name_width, name_rows)
        return width <= cls.room(area) and height <= area.height

    @staticmethod
    def _row_cells(row: tuple[ToastRun, ...]) -> int:
        return sum(cell_len(run.text) for run in row)

    @property
    def box(self) -> tuple[int, int]:
        content_w = max((self._row_cells(row) for row in self.rows), default=0)
        width, height = self.framed(content_w, len(self.rows))
        return min(width, self.room(self.area)), height

    def viewport(self, view: SessionView) -> tuple[Region, ...]:
        """The view's scrolling message viewport in screen cells; none in a view without a
        conversation, or one that cannot contain even a one-cell, one-row framed name."""
        return tuple(region for conversation in view.query(Conversation)
                     for region in (conversation.window.scrollable_content_region,)
                     if self.holds(region, 1, 1))

    def present(self, card: SwitchToastCard, area: Region) -> None:
        self.card = card
        self.fit(area)
        self.display = True
        self.run_effect(TAB_TOAST)
        self.refresh(layout=True)

    def retire(self) -> None:
        """No conversation, or one too small for the framed name: no name stays over another view."""
        self.stop_effect(TAB_TOAST)
        self.display = False

    def fit(self, area: Region) -> bool:
        """Fit and centre the card in the message viewport; whether its place or size changed."""
        if self.card is None:
            return False
        self.area = area
        layout = self.toast_layout()
        large = _large_text_rows(self.card.current)
        extra_rows = layout.terminal_extra_rows(self.card)
        fits_large = self.holds(area, cell_len(large[0]), len(large) + extra_rows)
        max_inner = max(1, self.room(area) - 2 * self.MARGIN[1] - 2)
        self.rows = layout.terminal_rows(
            self.card,
            max_inner=max_inner,
            large_rows=large if fits_large else (),
        )
        width, height = self.box
        placed = Region(area.x + (area.width - width) // 2,
                        area.y + (area.height - height) // 2, width, height)
        moved, self.placed = placed != self.placed, placed
        self.styles.width, self.styles.height = width, height
        self.absolute_offset = placed.offset
        return moved

    def refit(self, _screen: Screen) -> None:
        """A layout that moves the viewport while the name shows refits it, without restarting its swell."""
        if not self.display:
            return
        source = self.app.workspace_sessions.source
        areas = tuple(area for view in self.over if source.shown(view) for area in self.viewport(view))
        if not areas:
            self.retire()
        elif self.fit(areas[0]):
            self.refresh(layout=True)

    @on(Show)
    def on_show(self) -> None:
        super().on_show()
        self.repaint()

    def redraw(self) -> None:
        """The clock's paint request: the toast leaves the layout once its swell ends."""
        self.display = self.effect_in_motion(TAB_TOAST)
        self.repaint_lines()

    def render_line(self, y: int, paint: PaintState) -> Strip:
        colours = self.app.colours
        amount = self.effect_frame(TAB_TOAST).value
        background = colours.mixed(
            self.background_colour, self.surface_colour, amount
        ).rich_color
        frame = Style(
            color=colours.mixed(self.background_colour, self.border_colour, amount).rich_color,
            bgcolor=background,
        )
        blank = Style(bgcolor=background)
        width, height = self.box
        inner = max(0, width - 2)
        if y == 0 or y == height - 1:
            left, right = ("╭", "╮") if y == 0 else ("╰", "╯")
            return Strip([Segment(left + "─" * inner + right, frame)], width)
        line = y - 1 - self.MARGIN[0]
        row = self.rows[line] if 0 <= line < len(self.rows) else ()
        row_cells = self._row_cells(row)
        padding = max(0, inner - row_cells)
        left_pad = padding // 2
        right_pad = padding - left_pad
        segments = [Segment("│", frame), Segment(" " * left_pad, blank)]
        for run in row:
            style = Style(
                color=colours.mixed(self.background_colour, run.role.colour, amount).rich_color,
                bgcolor=background,
                bold=run.role.bold,
            )
            segments.append(Segment(run.text, style))
        segments.append(Segment(" " * right_pad, blank))
        segments.append(Segment("│", frame))
        return Strip(segments, width)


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
