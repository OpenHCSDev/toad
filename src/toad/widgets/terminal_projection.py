"""Textual schedules viewport repaints from the shared terminal document."""

from __future__ import annotations

from dataclasses import dataclass

from live_surfaces.projection import SurfaceRepaint
from live_surfaces.terminal.ansi import TerminalDamage
from textual.geometry import Region, Size


@dataclass(frozen=True)
class ViewportRepaint(SurfaceRepaint):
    projection: TerminalStateProjection
    scroll_y: int
    height: int
    width: int

    def repaint_all(self) -> None:
        self.projection.refresh()

    def repaint_rows(self, start: int, stop: int) -> None:
        top = max(start, self.scroll_y)
        bottom = min(stop, self.scroll_y + self.height)
        if top < bottom:
            self.projection.refresh(Region(0, top - self.scroll_y, self.width, bottom - top))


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
