"""Shared rendering of the owning ANSI model; no terminal process lifetime."""
from __future__ import annotations

from dataclasses import dataclass

from live_surfaces.terminal.ansi import BufferRepaint, TerminalDamage, TerminalRepaint
from textual.geometry import Region, Size



@dataclass(frozen=True)
class ProjectedViewport:
    """Shared viewport slice state read by both whole-viewport and per-buffer repaints."""

    projection: TerminalStateProjection
    scroll_y: int
    visible_lines: frozenset[int]


@dataclass(frozen=True)
class BufferBand(ProjectedViewport, BufferRepaint):
    """One buffer's rows in a terminal view: its whole band, and where its folded lines sit."""

    whole_region: Region
    line_offset: int
    width: int

    def whole(self) -> None:
        self.projection.refresh(self.whole_region)

    def lines(self, line_numbers: set[int]) -> None:
        rows = {line_no + self.line_offset for line_no in line_numbers}
        refresh_lines = [
            Region(0, y - self.scroll_y, self.width, 1)
            for y in sorted(rows & self.visible_lines)
        ]
        if refresh_lines:
            self.projection.refresh(*refresh_lines)


@dataclass(frozen=True)
class ViewportRepaint(ProjectedViewport, TerminalRepaint):
    """A terminal view at one scroll position, repainting what a write damaged."""

    def repaint_all(self) -> None:
        self.projection.refresh()

    def buffer_repaints(self) -> tuple[BufferBand, BufferBand]:
        state = self.projection.state
        width = self.projection.region.width
        scrollback_height = state.scrollback_buffer.height
        alternate_height = state.alternate_buffer.height
        return (
            BufferBand(self.projection, self.scroll_y, self.visible_lines,
                       Region(0, 0, width, scrollback_height), 0, width),
            BufferBand(self.projection, self.scroll_y, self.visible_lines,
                       Region(0, scrollback_height - self.scroll_y, width,
                              scrollback_height + alternate_height),
                       scrollback_height, width),
        )


class TerminalStateProjection:
    def project_state(self, damage: TerminalDamage) -> None:
        """Paint the owning ANSI state without decoding or replaying output."""
        self._update_from_state(damage)
        self.display = self.state.alternate_screen or not self.state.scrollback_buffer.is_blank
        if self._alternate_screen != self.state.alternate_screen:
            self.post_message(
                self.AlternateScreenChanged(self, enabled=self.state.alternate_screen)
            )
        self._alternate_screen = self.state.alternate_screen

    def _update_from_state(self, damage: TerminalDamage) -> None:
        if self.state.current_directory:
            self.current_directory = self.state.current_directory
            self.finalize()
        width = self.state.width
        height = self.state.scrollback_buffer.height

        if self.state.alternate_screen:
            height += self.state.alternate_buffer.height
        self.virtual_size = Size(min(self.state.buffer.max_line_width, width), height)
        if self._anchored and not self._anchor_released:
            self.scroll_y = self.max_scroll_y

        scroll_y = int(self.scroll_y)
        visible_lines = frozenset(range(scroll_y, scroll_y + height))
        damage.repaint(ViewportRepaint(self, scroll_y, visible_lines))
