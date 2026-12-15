from functools import cached_property
from typing import ClassVar

from rich.segment import Segment
from textual import on
from textual.events import Mount
from textual.reactive import reactive
from textual.strip import Strip
from textual.style import Style
from textual.text_format import TextFormat
from textual.visual import RenderOptions, Visual
from ui_theme.effects import ACTIVITY_SWEEP, Ribbon
from ui_theme.scheme import BackgroundColour

from toad.client.prompt_stack import ReadsBusy, SweepEffect
from toad.frame_presentation import Animated, EffectInContent
from toad.native_style import FullWidth, OneRow
from toad.textual_colours import BlockInk, FullInk


class ThrobberVisual(Visual):
    """The activity sweep: a band of theme colours moving across one row.

    `ui_theme.effects.ACTIVITY_SWEEP` says which colours and how fast; the
    app's colours backend paints the frame the animation shows now.
    """

    def __init__(self, throbber: AboveThrobber) -> None:
        self.throbber = throbber

    def render_strips(
        self, width: int, height: int | None, style: Style, options: RenderOptions
    ) -> list[Strip]:
        throbber = self.throbber
        base = Strip([Segment("█" * width, style.rich_style)], cell_length=width)
        frame = throbber.effect_frame(throbber.effect)
        return [throbber.app.colours.paint_gradient(frame, base, edge=throbber.ink_edge)]

    def get_optimal_width(self, rules: TextFormat, container_width: int) -> int:
        return container_width

    def get_height(self, rules: TextFormat, width: int) -> int:
        return 1


class AboveThrobber(ReadsBusy, SweepEffect, EffectInContent, FullWidth, OneRow, Animated[Ribbon]):
    """The bar above the status, in whole blocks."""

    _paint_only_render = True
    busy = reactive(False, layout=False)
    ink_edge: ClassVar[type[BlockInk]] = FullInk

    @cached_property
    def _busy_visual(self) -> ThrobberVisual:
        return ThrobberVisual(self)

    @on(Mount)
    def on_mount(self) -> None:
        self.watch_busy(self.busy)

    def watch_busy(self, busy: bool) -> None:
        if busy and self.is_mounted:
            if self.effect not in self.effects:
                self.run_effect(self.effect)
        else:
            self.stop_effect(self.effect)
        self.refresh()

    def render(self) -> ThrobberVisual | str:
        return self._busy_visual if self.busy else ""

    def compute_busy(self) -> bool:
        return self.read_busy()

    def sync(self) -> None:
        """Read the activity owner again, and let the reactive do the rest."""
        # The read *is* the recompute; it is bound to a name only because a bare
        # attribute read looks like a mistake and lints as one.
        _recomputed = self.busy
