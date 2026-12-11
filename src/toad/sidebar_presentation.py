"""Sidebar space follows the same phone-page/desktop-window policy in both frontends."""

from __future__ import annotations

from typing import Self

from toad.geometry import Size
from toad.screen_width import ScreenWidth
from toad.sidebar_placement import SidebarEdge
from toad.window_presentation import BesideApp, FillsApp, WindowPresentation


class SidebarWindowPresentation(WindowPresentation, declared_name=None):
    """The shared packer asks one width policy for pane space and conversation clearance."""

    @classmethod
    def for_viewport(cls, viewport: Size) -> type[Self]:
        return cls.for_width(ScreenWidth.of(viewport.width))

    @classmethod
    def requested_extent(cls, axis: type[SidebarEdge], total: int, percentage: int) -> int:
        return max(axis.minimum, total * percentage // 100)

    @classmethod
    def conversation_reserve(cls, axis: type[SidebarEdge]) -> int:
        return axis.conversation_minimum


class FilledSidebar(SidebarWindowPresentation, FillsApp):
    """A phone page uses its axis's available space instead of reserving a desktop pane."""

    @classmethod
    def requested_extent(cls, axis: type[SidebarEdge], total: int, percentage: int) -> int:
        return total

    @classmethod
    def conversation_reserve(cls, axis: type[SidebarEdge]) -> int:
        return 0


class BesideSidebar(SidebarWindowPresentation, BesideApp):
    """Desktop panes retain their saved size and leave conversation space beside them."""
