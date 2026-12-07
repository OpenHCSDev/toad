"""Shared UI colour tones and chrome role declarations for both Textual and Qt.

Every surface tone, tab chrome role, sidebar toggle tint, scrollbar role, and floating
surface tone is declared here once on `ui_theme.scheme.ThemeColour` / `ToneColour`.
Because `ToneColour` subclasses register with `ui_theme`'s `BlendColour` family at import
time, Textual's `TextualColours` and Qt's `QtLineRenderer` resolve identical 24-bit RGB
values for every scheme (including pywal's `wal` palette) with zero parallel colour
copies between frontends.
"""

from __future__ import annotations

import colorsys
from collections.abc import Callable
from typing import ClassVar

from ui_theme.colour import Rgb
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    BlendColour,
    BlockCursorBackgroundColour,
    BlockCursorForegroundColour,
    ErrorColour,
    FloatHoverToneColour,
    FloatToneColour,
    ForegroundColour,
    HeaderToneColour,
    InputToneColour,
    MutedColour,
    PrimaryColour,
    SelectedTabToneColour,
    SidebarToneColour,
    ThemeColour,
    ToneColour,
)


class HueToneColour(ToneColour):
    """A sidebar surface stepped toward a theme hue instead of toward the foreground.

    Rows on it read as a different family from rows on the neutral sidebar tones.
    Without RGB (a native ANSI palette) it resolves to the background, like every
    derived tone.
    """

    hue: ClassVar[type[ThemeColour]] = PrimaryColour
    amount: ClassVar[float]

    @classmethod
    def resolve_rgb(cls, read: Callable[[type[ThemeColour]], Rgb]) -> Rgb:
        return SidebarToneColour.resolve_rgb(read).blend(read(cls.hue), cls.amount)


class ChannelRowTone(HueToneColour):
    """Alternating sidebar channel row surfaces stepped toward the theme hue."""


class ChannelRowToneColour(ChannelRowTone):
    """A channel row of the channel list."""

    name = "tone-channel-row"
    amount = 0.13


class ChannelAlternateRowToneColour(ChannelRowTone):
    """Every other channel row, one more step toward the hue."""

    name = "tone-channel-row-alternate"
    amount = 0.2


class SidebarToggleToneColour(HueToneColour):
    """The sidebar collapse/resize edge bar, tinted 8% toward PrimaryColour over the sidebar."""

    name = "tone-sidebar-toggle"
    amount = 0.08


class SidebarHeaderToneColour(HueToneColour):
    """The sidebar's top search/header strip, matching the toggle bar's tint so the bar
    transitions cleanly into the tree instead of a flat grey band."""

    name = "tone-sidebar-header"
    amount = 0.08


class SidebarSearchBorderToneColour(HueToneColour):
    """Unfocused border for the sidebar search input, carrying the theme hue."""

    name = "tone-sidebar-search-border"
    amount = 0.24


class TreeDisclosureToneColour(HueToneColour):
    """A tree row's expand/collapse button surface: stepped clearly toward the theme hue
    so the disclosure reads as a button against both neutral and channel row tones."""

    name = "tone-tree-disclosure"
    amount = 0.36


class TreeDisclosureHoverToneColour(HueToneColour):
    """Hover or pressed fill for a tree expand/collapse button."""

    name = "tone-tree-disclosure-hover"
    amount = 0.48


class InputSurfaceToneColour(ToneColour):
    """Single-line input surface matching Textual's `$surface` (`background` lightened 7.5%)."""

    name = "tone-input-surface"
    amount = 0.075

    @classmethod
    def resolve_rgb(cls, read: Callable[[type[ThemeColour]], Rgb]) -> Rgb:
        bg = read(BackgroundColour)
        hue, lightness, saturation = colorsys.rgb_to_hls(
            bg.red / 255.0, bg.green / 255.0, bg.blue / 255.0
        )
        red, green, blue = colorsys.hls_to_rgb(
            hue, max(0.0, min(1.0, lightness + cls.amount)), saturation
        )
        return Rgb(round(red * 255), round(green * 255), round(blue * 255))


class InputBorderToneColour(ToneColour):
    """Unfocused input border matching Textual's `$border-blurred`."""

    name = "tone-input-border"
    amount = 0.08

    @classmethod
    def resolve_rgb(cls, read: Callable[[type[ThemeColour]], Rgb]) -> Rgb:
        return read(BackgroundColour).blend(read(ForegroundColour), cls.amount)


class SurfaceInkColour(BlendColour):
    """Ink a fixed share of the way from the surface it is drawn on toward the foreground.

    Text, not a surface: never a `ToneColour`. Every tone is a surface text is read on, and
    `MutedColour` must read on each, so an ink listed as a tone pulled muted text up to the
    foreground in every theme (and resolved to the background on a native ANSI palette).
    """

    surface: ClassVar[type[BlendColour]]
    amount: ClassVar[float]

    @classmethod
    def blend_amount(cls, background: Rgb, foreground: Rgb, read: Callable[[type[ThemeColour]], Rgb]) -> float:
        on = cls.surface.blend_amount(background, foreground, read)
        return on + (1 - on) * cls.amount


class InputPlaceholderToneColour(SurfaceInkColour):
    """Muted input placeholder ink with clear contrast over both `InputToneColour` and
    `InputSurfaceToneColour`."""

    name = "tone-input-placeholder"
    surface = InputToneColour
    amount = 0.45


class DisabledHeaderInkToneColour(SurfaceInkColour):
    """Disabled navigation button ink matching Textual's `DisabledHeaderButtonLook` (38% foreground)."""

    name = "tone-header-disabled-ink"
    surface = SidebarToneColour
    amount = 0.38


class TabHoverToneColour(ToneColour):
    """An inactive tab hover fill and tab underline track: HeaderToneColour stepped 10%
    toward ForegroundColour."""

    name = "tone-tab-hover"
    amount = 0.1

    @classmethod
    def resolve_rgb(cls, read: Callable[[type[ThemeColour]], Rgb]) -> Rgb:
        return HeaderToneColour.resolve_rgb(read).blend(read(ForegroundColour), cls.amount)


class ScrollbarTrackToneColour(ToneColour):
    """Scrollbar track colour matching Textual's `$scrollbar-background` (`background-darken-1`)."""

    name = "tone-scrollbar-track"
    amount = 0.075

    @classmethod
    def resolve_rgb(cls, read: Callable[[type[ThemeColour]], Rgb]) -> Rgb:
        bg = read(BackgroundColour)
        hue, lightness, saturation = colorsys.rgb_to_hls(
            bg.red / 255.0, bg.green / 255.0, bg.blue / 255.0
        )
        red, green, blue = colorsys.hls_to_rgb(
            hue, max(0.0, min(1.0, lightness - cls.amount)), saturation
        )
        return Rgb(round(red * 255), round(green * 255), round(blue * 255))


class ScrollbarThumbToneColour(ToneColour):
    """Scrollbar slider colour matching Textual's `$scrollbar` (track + 40% PrimaryColour)."""

    name = "tone-scrollbar-thumb"
    amount = 0.4

    @classmethod
    def resolve_rgb(cls, read: Callable[[type[ThemeColour]], Rgb]) -> Rgb:
        return ScrollbarTrackToneColour.resolve_rgb(read).blend(read(PrimaryColour), cls.amount)


class ScrollbarHoverToneColour(ToneColour):
    """Scrollbar slider hover colour matching Textual's `$scrollbar-hover` (track + 50% PrimaryColour)."""

    name = "tone-scrollbar-hover"
    amount = 0.5

    @classmethod
    def resolve_rgb(cls, read: Callable[[type[ThemeColour]], Rgb]) -> Rgb:
        return ScrollbarTrackToneColour.resolve_rgb(read).blend(read(PrimaryColour), cls.amount)


class WorkspaceTabTones:
    """Single colour declaration for the workspace navigation bar and session tabs across
    Textual (`WorkspaceHeader`, `SessionLabel`, `SessionTabClose`, `Underline`) and Qt
    (`QtToadApp.paint_chrome_colours`, `QtSessionTabBar`).

    Three stepped tiers keep inter-tab gaps and active/inactive tabs visually distinct:
    `bar_tone` (strip + gaps) -> `inactive_tab_tone` -> `selected_tab_tone`."""

    bar_tone: ClassVar[type[ThemeColour]] = SidebarToneColour
    inactive_tab_tone: ClassVar[type[ThemeColour]] = HeaderToneColour
    selected_tab_tone: ClassVar[type[ThemeColour]] = SelectedTabToneColour
    hover_tone: ClassVar[type[ThemeColour]] = TabHoverToneColour
    underline_colour: ClassVar[type[ThemeColour]] = AccentColour
    active_text_colour: ClassVar[type[ThemeColour]] = ForegroundColour
    inactive_text_colour: ClassVar[type[ThemeColour]] = MutedColour
    close_idle_colour: ClassVar[type[ThemeColour]] = MutedColour
    close_hover_colour: ClassVar[type[ThemeColour]] = ErrorColour
    unread_badge_colour: ClassVar[type[ThemeColour]] = AccentColour
    header_button_hover_bg: ClassVar[type[ThemeColour]] = BlockCursorBackgroundColour
    header_button_hover_fg: ClassVar[type[ThemeColour]] = BlockCursorForegroundColour
    header_button_disabled_fg: ClassVar[type[ThemeColour]] = DisabledHeaderInkToneColour


class ScrollbarTones:
    """Single colour declaration for scrollbars across frontends, matching Textual's
    `$scrollbar-background` / `$scrollbar` / `$scrollbar-hover` / `$scrollbar-active`."""

    track_colour: ClassVar[type[ThemeColour]] = ScrollbarTrackToneColour
    thumb_colour: ClassVar[type[ThemeColour]] = ScrollbarThumbToneColour
    hover_colour: ClassVar[type[ThemeColour]] = ScrollbarHoverToneColour
    active_colour: ClassVar[type[ThemeColour]] = PrimaryColour


class FloatSurfaceTones:
    """Single colour declaration for floating surfaces (toasts, notices, pending overlays)."""

    background_tone: ClassVar[type[ThemeColour]] = FloatToneColour
    hover_tone: ClassVar[type[ThemeColour]] = FloatHoverToneColour


class TreeDisclosureTones:
    """Single colour declaration for tree expand/collapse buttons across Textual and Qt."""

    surface_tone: ClassVar[type[ThemeColour]] = TreeDisclosureToneColour
    hover_tone: ClassVar[type[ThemeColour]] = TreeDisclosureHoverToneColour
    ink_colour: ClassVar[type[ThemeColour]] = ForegroundColour
