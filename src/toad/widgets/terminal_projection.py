"""Textual schedules viewport repaints from the shared terminal document."""

from __future__ import annotations

from dataclasses import dataclass

from live_surfaces.terminal.ansi import TerminalDamage
from textual.geometry import Region, Size
from toad.client.terminal_panel import ClippedViewportRepaint


@dataclass(frozen=True)
class ViewportRepaint(ClippedViewportRepaint):
    projection: TerminalStateProjection
    scroll_y: int
    height: int
    width: int

    @property
    def first_row(self) -> int:
        return self.scroll_y

    @property
    def visible_row_count(self) -> int:
        return self.height

    def repaint_all(self) -> None:
        self.projection.refresh()

    def repaint_visible(self, offset: int, count: int) -> None:
        self.projection.refresh(Region(0, offset, self.width, count))


class TerminalStateProjection:
    def project_state(self, damage: TerminalDamage) -> None:
        """Paint the owning ANSI state without decoding or replaying output."""
        self._update_from_state(damage)
        self.display = self.state.row_count > 0
        if self._alternate_screen != self.state.alternate_screen:
            self.post_message(
                self.AlternateScreenChanged(self, enabled=self.state.alternate_screen)
            )
        self._alternate_screen = self.state.alternate_screen

    def _update_from_state(self, damage: TerminalDamage) -> None:
        if self.state.current_directory:
            self.current_directory = self.state.current_directory
            self.finalize()
        self.virtual_size = Size(self.state.width, self.state.row_count)
        if self._anchored and not self._anchor_released:
            self.scroll_y = self.max_scroll_y
        self.state.repaint(damage, ViewportRepaint(
            self, int(self.scroll_y), self.scrollable_content_region.height,
            self.scrollable_content_region.width,
        ))
