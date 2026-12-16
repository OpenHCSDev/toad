"""Pointer adapters for Textual's existing selection owners.

Focus owns widget-row selection; OptionList.highlighted owns virtual-row selection.
Hover is an input to those owners, never another independently rendered state.
"""

from typing import ClassVar

from rich.cells import cell_len
from rich.style import Style
from textual import events, on
from textual.content import Content
from textual.strip import Strip
from textual.visual import VisualType, visualize
from textual.widgets import Label, OptionList, Static
from toad.native_style import ClickableRow, MutedStatic, PointerCursor, SecondaryText
from toad.widget_actions import ActivationKeys
from ui_theme.effects import NEW_TEXT, Band, Frame
from ui_theme.scheme import (
    BlockCursorBackgroundColour,
    BlockCursorForegroundColour,
    ThemeColour,
)

from toad.client.name_wave import NameWave
from toad.frame_presentation import Animated
from toad.tone_paint import UntintedTonePaint


class AnimatedStatic[FrameT: Frame](Animated[FrameT], Static):
    """Static text widget driven by the shared frame animation clock."""


class ChangingText[FrameT: Frame](AnimatedStatic[FrameT]):
    """Changed content fades into its own colours through the shared app clock."""

    text_fades = (NEW_TEXT,)

    def update(self, content: VisualType = "", *, layout: bool | None = None) -> None:
        """New content redraws and fades in; content that draws like what is shown changes nothing,
        not even layout. A link resolved later, or a theme's new colours, keeps the text but draws
        differently."""
        markup = self._render_markup
        if self.visual.draws_like(visualize(self, content, markup)):
            return
        super().update(content, layout=layout)
        if self.is_mounted:
            for effect in self.text_fades:
                self.run_effect(effect)


class ViewLabel(NameWave, AnimatedStatic[Band]):
    """A working view waves through its own name (the shared `NameWave`); emphasis is
    independent of content fades."""

    def wave_running(self) -> bool:
        return self.name_wave in self.effects

    def start_wave(self) -> None:
        self.run_effect(self.name_wave)

    def stop_wave(self) -> None:
        self.stop_effect(self.name_wave)

    def wave_phase(self) -> float:
        return self.effect_frame(self.name_wave).start

    def wave_cells(self) -> tuple[tuple[int, int], ...]:
        """The wave's cells in this terminal row."""
        return self.band_spans(self.effect_frame(self.name_wave), self.size.width)

    def repaint_wave(self) -> None:
        """Paint the rows this view's name occupies."""
        self.repaint_lines()

    def redraw(self) -> None:
        """A wave repaints only when its band reaches different terminal cells."""
        wave_only = self.wave_running() and not any(
            self.effect_in_motion(fade) for fade in self.text_fades
        )
        if wave_only:
            self.wave_frame_drawn()
            return
        super().redraw()

    def activity_content(self, label: Content, busy: bool, *, prefix: Content) -> Content:
        """The row's own label, working or not: the typed status starts the wave without
        changing the label or firing a content fade. The shared app clock owns its frames."""
        self.follow_activity(busy)
        return Content.assemble(prefix, label)

    @property
    def current(self) -> bool:
        return False

    def line_effect(self, y: int):
        return self.name_wave if self.wave_running() and y == 0 else None

    def decorate_line(self, line: Strip, y: int) -> Strip:
        """The current target's name is bold and underlined; the line under it is not, or the
        underline runs through its glyphs. A highlighted row's ink goes over every segment's own
        colour, so no text is left in its resting colour on the highlight."""
        current = self.current
        line = self.emphasize(line, Style(bold=current or self.name_bold(), underline=current and not y), y)
        return self.highlight_ink(line)

    def highlight_ink(self, line: Strip) -> Strip:
        """A label nothing highlights keeps its segments' own colours."""
        return line

    def title_span(self, line: Strip) -> tuple[int, int]:
        """The cells of the first line that are its title: the whole line."""
        return 0, line.cell_length

    def emphasis_span(self, line: Strip, y: int) -> tuple[int, int]:
        """The cells of line `y` the row's emphasis may cover: the title on the first line,
        the whole of any line under it."""
        return (0, line.cell_length) if y else self.title_span(line)

    def text_span(self, line: Strip, y: int) -> tuple[int, int]:
        """The emphasis span without the blank cells around its text."""
        first, last = self.emphasis_span(line, y)
        text = line.crop(first, last).text
        start = first + cell_len(text) - cell_len(text.lstrip())
        return start, max(start, first + cell_len(text.rstrip()))

    def effect_span(self, line: Strip, y: int) -> tuple[int, int]:
        """The name wave plays over the title's text, never its padding or the row's buttons."""
        return self.text_span(line, y)

    def emphasize(self, line: Strip, style: Style, y: int) -> Strip:
        """The text in the line's emphasis span carries the row's current-target emphasis; the
        blank cells around it do not, or the underline runs on under the padding."""
        start, end = self.text_span(line, y)
        return Strip.join((line.crop(0, start), line.crop(start, end).apply_style(style),
                           line.crop(end, line.cell_length)))

    def paint_current(self) -> None:
        self.refresh(layout=False)


class HoverSelection(UntintedTonePaint):
    """Paint a control from native pointer/focus state, without CSS transitions."""

    highlight_foreground: ClassVar[type[ThemeColour] | None] = BlockCursorForegroundColour
    highlight_background: ClassVar[type[ThemeColour] | None] = BlockCursorBackgroundColour
    highlighted_text_style = Style()

    @property
    def text_background(self) -> type[ThemeColour]:
        return (self.highlight_background
                if self.paint_highlighted and self.highlight_background is not None
                else super().text_background)

    @property
    def paint_highlighted(self):
        return not self.disabled and (self.has_focus or self.mouse_hover)

    @property
    def paint_foreground(self):
        return (self.app.colours.colour(self.highlight_foreground)
                if self.paint_highlighted and self.highlight_foreground else None)

    @property
    def paint_background(self):
        return (self.app.colours.colour(self.highlight_background)
                if self.paint_highlighted and self.highlight_background else None)

    @property
    def paint_text_style(self):
        return self.highlighted_text_style if self.paint_highlighted else None

    def watch_mouse_hover(self):
        self.refresh_paint()


class InlineSelection(HoverSelection):
    """An inline action adds emphasis without replacing its colours."""

    highlight_foreground = highlight_background = None
    highlighted_text_style = Style(underline=True)


class SecondaryInlineSelection(InlineSelection, SecondaryText):
    """An inline selection rendered in the theme's secondary ink."""


class ColourSelection(HoverSelection):
    """A handle changes only its ink, keeping its declared surface and text."""

    highlight_background = None


class ClickFocusable:
    """Keyboard-focusable widget whose pointer clicks act without taking focus."""

    can_focus = True

    def focus_on_click(self) -> bool:
        return False


class HoverMutedStatic(HoverSelection, MutedStatic):
    """Muted static control with hover highlight."""


class ClickableMutedStatic(ClickableRow, MutedStatic):
    """Muted static control styled as a clickable row."""


class HoverActionStatic(ClickableRow, ActivationKeys, HoverMutedStatic):
    """Clickable, hover-highlighted, keyboard-activatable muted static control."""


class PointerSecondaryLabel(SecondaryInlineSelection, PointerCursor, Label):
    """Secondary-ink inline selection label with a pointer cursor."""


class SelectionOptionList(OptionList):
    @on(events.MouseMove)
    def _on_mouse_move(self, event: events.MouseMove) -> None:
        event.prevent_default()
        self._mouse_hovering_over = None
        index = event.style.meta.get("option")
        if isinstance(index, int) and 0 <= index < self.option_count:
            if index != self.highlighted and not self.get_option_at_index(index).disabled:
                self.highlighted = index
