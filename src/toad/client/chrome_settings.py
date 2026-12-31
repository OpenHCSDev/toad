from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from python_introspect.nominal.field_codec import WireName
from annotated_types import Ge, Le
from python_introspect import FieldLabel
from toad.client.chrome_effects import list_chrome, overlays, sidebar_chrome
from toad.setting_declarations import SettingsDeclaration


@dataclass(frozen=True)
class ListChromeSettings(SettingsDeclaration):
    row_separators: Annotated[
        bool,
        FieldLabel("Show list row separators"),
        list_chrome,
        WireName("row-separators"),
    ] = True
    """Draw slim 1px horizontal dividers between rows in filter dialogs and sidebar lists/trees."""

    separator_opacity: Annotated[
        int,
        FieldLabel("Row separator opacity (%)"),
        Ge(0),
        Le(100),
        list_chrome,
        WireName("separator-opacity"),
    ] = 35
    """Opacity of list/tree row dividers (0–100%)."""

    row_padding: Annotated[
        int,
        FieldLabel("List row vertical padding (px)"),
        Ge(0),
        Le(12),
        list_chrome,
        WireName("row-padding"),
    ] = 4
    """Vertical padding above and below each row in filter lists and pickers."""

    selection_rail: Annotated[
        bool,
        FieldLabel("Show accent selection rail"),
        list_chrome,
        WireName("selection-rail"),
    ] = True
    """Draw a 2px accent bar on the left edge of the selected row."""

    border_radius: Annotated[
        int,
        FieldLabel("Control corner radius (px)"),
        Ge(0),
        Le(12),
        list_chrome,
        WireName("border-radius"),
    ] = 4
    """Corner radius of inputs, buttons, lists, tables, and dialog tabs (0–12 px)."""


@dataclass(frozen=True)
class OverlayChromeSettings(SettingsDeclaration):
    scrollbar_still_ms: Annotated[
        int,
        FieldLabel("Overlay scrollbar idle delay (ms)"),
        Ge(200),
        Le(5000),
        overlays,
        WireName("scrollbar-still-ms"),
    ] = 1000
    """How long a scroll area stays still before its overlay scrollbar fades out."""

    scrollbar_thickness: Annotated[
        int,
        FieldLabel("Scrollbar thickness (px)"),
        Ge(4),
        Le(24),
        overlays,
        WireName("scrollbar-thickness"),
    ] = 12
    """Width of vertical scrollbars and height of horizontal scrollbars at 100% zoom."""

    scrollbar_radius: Annotated[
        int,
        FieldLabel("Scrollbar handle corner radius (px)"),
        Ge(0),
        Le(12),
        overlays,
        WireName("scrollbar-radius"),
    ] = 2
    """Corner radius of scrollbar thumbs across sidebar trees and overlay scrollbars."""

    scrollbar_min_thumb: Annotated[
        int,
        FieldLabel("Scrollbar minimum thumb size (px)"),
        Ge(12),
        Le(64),
        overlays,
        WireName("scrollbar-min-thumb"),
    ] = 24
    """Minimum length of a scrollbar handle so long histories remain easy to grab."""

    max_notices: Annotated[
        int,
        FieldLabel("Max stacked notices"),
        Ge(1),
        Le(10),
        overlays,
        WireName("max-notices"),
    ] = 3
    """Maximum floating notice cards shown at once; older notices give way to newer ones."""

    notice_border_opacity: Annotated[
        int,
        FieldLabel("Notice border opacity (%)"),
        Ge(0),
        Le(100),
        overlays,
        WireName("notice-border-opacity"),
    ] = 45
    """Opacity of the outer border on floating notice and pending-work cards (0–100%)."""

    notice_radius: Annotated[
        int,
        FieldLabel("Notice corner radius (px)"),
        Ge(0),
        Le(16),
        overlays,
        WireName("notice-radius"),
    ] = 4
    """Corner radius of floating notice and pending-work cards."""

    toast_radius: Annotated[
        int,
        FieldLabel("Tab-switch toast corner radius (px)"),
        Ge(0),
        Le(24),
        overlays,
        WireName("toast-radius"),
    ] = 10
    """Corner radius of the floating tab-switch name overlay."""

    toast_padding_x: Annotated[
        int,
        FieldLabel("Tab-switch toast horizontal padding (px)"),
        Ge(4),
        Le(40),
        overlays,
        WireName("toast-padding-x"),
    ] = 18
    """Horizontal padding inside the floating tab-switch name overlay."""

    toast_padding_y: Annotated[
        int,
        FieldLabel("Tab-switch toast vertical padding (px)"),
        Ge(2),
        Le(32),
        overlays,
        WireName("toast-padding-y"),
    ] = 12
    """Vertical padding inside the floating tab-switch name overlay."""


@dataclass(frozen=True)
class SidebarChromeSettings(SettingsDeclaration):
    panel_header_padding: Annotated[
        int,
        FieldLabel("Panel header vertical padding (px)"),
        Ge(0),
        Le(16),
        sidebar_chrome,
        WireName("panel-header-padding"),
    ] = 4
    """Vertical padding above and below each collapsible sidebar panel header."""

    search_padding_y: Annotated[
        int,
        FieldLabel("Search input vertical padding (px)"),
        Ge(0),
        Le(12),
        sidebar_chrome,
        WireName("search-padding-y"),
    ] = 3
    """Vertical padding inside sidebar search inputs."""

    search_radius: Annotated[
        int,
        FieldLabel("Search input corner radius (px)"),
        Ge(0),
        Le(12),
        sidebar_chrome,
        WireName("search-radius"),
    ] = 2
    """Corner radius of sidebar search inputs."""

    show_search_divider: Annotated[
        bool,
        FieldLabel("Show search bar divider"),
        sidebar_chrome,
        WireName("show-search-divider"),
    ] = True
    """Draw a 1px divider below the sidebar search bar."""

    picker_padding_y: Annotated[
        int,
        FieldLabel("Panel picker vertical padding (px)"),
        Ge(0),
        Le(12),
        sidebar_chrome,
        WireName("picker-padding-y"),
    ] = 4
    """Vertical padding inside the thread sidebar's panel picker combo box."""
