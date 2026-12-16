from __future__ import annotations
from toad.terminal_execution import ExecutionPresenter, ResizableTerminal
from toad.block_navigation import ConversationBlock
from dataclasses import dataclass

from time import monotonic
from typing import Awaitable, Callable

from textual.cache import LRUCache
from textual.content import Content

from textual import on
from textual import events
from textual.message import Message
from textual.reactive import reactive
from textual.selection import Selection
from textual.style import Style
from textual.visual import Visual
from textual.geometry import Size
from formbridge.key_declarations import NativeTextKeys
from textual.scroll_view import ScrollView
from textual._paint_state import PaintState
from textual.strip import Strip
from textual.timer import Timer

from live_surfaces.terminal import ansi
from live_surfaces.terminal.ansi import TerminalDamage
from textual.geometry import Region
from toad.client.terminal_panel import ClippedViewportRepaint


# Time required to double tab escape
ESCAPE_TAP_DURATION = 400 / 1000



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

class Terminal(
    ExecutionPresenter,
    ResizableTerminal,
    NativeTextKeys,
    ConversationBlock,
    TerminalStateProjection,
    ScrollView,
    can_focus=True,
):
    BINDING_GROUP_TITLE = "Terminal"
    HELP = """\
## Terminal

An embedded terminal running within Toad.
When the terminal has focus, it will take over the handling of keys.

Tap escape *twice* to exit.

"""

    CURSOR_STYLE = Style.parse("reverse")

    hide_cursor = reactive(False)

    @dataclass
    class TerminalMessage(Message):
        """A message emitted by a `Terminal`, whose `control` is that terminal."""

        terminal: Terminal

        @property
        def control(self) -> Terminal:
            return self.terminal

    @dataclass
    class Finalized(TerminalMessage):
        """Terminal was finalized."""

    @dataclass
    class AlternateScreenChanged(TerminalMessage):
        """Terminal enabled or disabled alternate screen."""

        enabled: bool

    @dataclass
    class LongRunning(TerminalMessage):
        """Terminal ran past its long-running threshold."""

    def __init__(
        self,
        *,
        name: str | None = None,
        disabled: bool = False,
        minimum_terminal_width: int = 0,
        size: tuple[int, int] | None = None,
        get_terminal_dimensions: Callable[[], tuple[int, int]] | None = None,
    ):
        super().__init__(
            name=name,
            disabled=disabled,
        )
        self.set_reactive(Terminal.auto_links, False)
        self._get_terminal_dimensions = get_terminal_dimensions

        self.state = ansi.TerminalState(self.write_process_stdin)

        if size is not None:
            self.state.update_size(*size)
        elif minimum_terminal_width:
            self.state.update_size(width=minimum_terminal_width)

        self.minimum_terminal_width = minimum_terminal_width

        self.max_window_width = 0
        self._escape_time = monotonic()
        self._escaping = False
        self._escape_reset_timer: Timer | None = None
        self._finalized: bool = False
        self.current_directory: str | None = None
        self._alternate_screen: bool = False
        self._terminal_render_cache: LRUCache[tuple, Strip] = LRUCache(1024)
        self._write_to_stdin: Callable[[str], Awaitable] | None = None
        self._write_count = 0
        self._long_running_timer: Timer | None = None

    @property
    def is_finalized(self) -> bool:
        """Finalized terminals will not accept writes or receive input."""
        return self._finalized

    @property
    def width(self) -> int:
        """Width of the terminal."""
        return self.state.width

    @property
    def height(self) -> int:
        """Height of the terminal."""
        return self.state.height

    @property
    def size(self) -> Size:
        return Size(self.width, self.height)

    @property
    def alternate_screen(self) -> bool:
        return self._alternate_screen

    def notify_style_update(self) -> None:
        """Clear cache when theme chages."""
        self._terminal_render_cache.clear()
        super().notify_style_update()

    def set_state(self, state: ansi.TerminalState) -> None:
        """Set the terminal state, if this terminal is to inherit an existing state.

        Args:
            state: Terminal state object.
        """
        self.state = state

    def set_write_to_stdin(self, write_to_stdin: Callable[[str], Awaitable]) -> None:
        """Set a callable which is invoked with input, to be sent to stdin.

        Args:
            write_to_stdin: Callable which takes a string.
        """
        self._write_to_stdin = write_to_stdin

    def finalize(self) -> None:
        """FInalize the terminal.

        The finalized terminal will reject new writes.
        Adds the TCSS class `-finalize`
        """
        if not self._finalized:
            if self._long_running_timer is not None:
                self._long_running_timer.stop()
            self._finalized = True
            self.state.show_cursor = False
            self._terminal_render_cache.clear()
            self.refresh()
            self.blur()
            self.post_message(self.Finalized(self))
            if not self.state.buffer.height:
                self.display = False

    def allow_focus(self) -> bool:
        """Prohibit focus when the terminal is finalized and couldn't accept input."""
        return not self.is_finalized

    def get_selection(self, selection: Selection) -> tuple[str, str]:
        """Get the text under the selection.

        Args:
            selection: Selection information.

        Returns:
            Tuple of extracted text and ending (typically "\n" or " ").
        """
        text = "\n".join(
            line_record.content.plain for line_record in self.state.buffer.lines
        )
        return selection.extract(text), "\n"

    @on(events.Resize)
    def _on_resize(self, event: events.Resize) -> None:
        if self._get_terminal_dimensions is None:
            width, height = self.scrollable_content_region.size
        else:
            width, height = self._get_terminal_dimensions()
        self.update_size(width, height)

    def update_size(self, width: int, height: int) -> None:
        old_width = self.state.width
        old_height = self.state.height

        self._terminal_render_cache.grow(height * 2)
        self.state.update_size(max(width, self.minimum_terminal_width), height)

        if not self.is_finalized and (old_width != self.width or old_height != self.height):
            self.resize_process(self.width, self.height)
        self._terminal_render_cache.clear()
        self.refresh()

    def resize_process(self, width: int, height: int) -> None:
        """A terminal with no process behind it has nothing to resize."""


    @on(events.Mount)
    def on_mount(self) -> None:
        self.anchor()
        if self._get_terminal_dimensions is None:
            width, height = self.scrollable_content_region.size
        else:
            width, height = self._get_terminal_dimensions()
        self.update_size(width, height)

    async def write(self, text: str, hide_output: bool = False) -> bool:
        """Write sequences to the terminal.

        Args:
            text: Text with ANSI escape sequences.
            hide_output: Do not update the buffers with visible text.

        Returns:
            `True` if the state visuals changed, `False` if no visual change.
        """
        if self._write_count and self._long_running_timer is None:

            def warn_long_run():
                """Warn about a long running command."""
                self.post_message(self.LongRunning(self))

            self._long_running_timer = self.set_timer(2, warn_long_run)
        self._write_count += 1

        damage = await self.state.write(text, hide_output=hide_output)
        self.project_state(damage)
        return damage.changes_anything()


    @on(events.Click)
    def on_click(self, event: events.Click) -> None:
        self.focus()
        event.stop()


    def render_line(self, y: int, paint: PaintState) -> Strip:
        scroll_x, scroll_y = self.scroll_offset
        strip = self._render_line(scroll_x, scroll_y + y, self.state.width, paint)
        return strip

    @on(events.Focus)
    def on_focus(self) -> None:
        self.border_subtitle = "Tap [b]esc[/b] [i]twice[/i] to exit"

    @on(events.Blur)
    def on_blur(self) -> None:
        self.border_subtitle = "Click to focus"

    def _render_line(self, x: int, y: int, width: int, paint: PaintState) -> Strip:
        selection = self.text_selection
        visual_style = paint.visual_style
        rich_style = visual_style.rich_style

        state = self.state
        if y < 0 or y >= state.row_count:
            return Strip.blank(width, rich_style)
        row = state.row(y)
        line_no, offset, line = row.line_number, row.offset, row.content
        cache_key: tuple | None = (
            id(row.content), y, row.line_updates, row.fold_updates,
        )

        draw_cursor = not self.hide_cursor and row.cursor_column is not None
        if draw_cursor:
            cache_key = None

        # get cached strip if there is no selection
        if (
            not selection
            and cache_key is not None
            and (strip := self._terminal_render_cache.get(cache_key))
        ):
            strip = strip.crop(x, x + width)
            strip = strip.adjust_cell_length(
                width, rich_style + row.padding_style
            )
            strip = strip.apply_offsets(x + offset, line_no)
            return strip

        # Only the native view turns the original model's styled text into
        # Textual content. A Strip cache hit does not repeat that work.
        line = Content.from_rich_text(line, self.app.console)
        if draw_cursor:
            cursor = row.cursor_column
            if cursor >= len(line):
                line = line.pad_right(cursor - len(line) + 1)
            line = line.stylize(self.CURSOR_STYLE, cursor, cursor + 1)

        # Apply selection
        if selection is not None and (select_span := selection.get_span(line_no)):
            start, end = select_span
            if end == -1:
                end = offset + len(line)
            selection_style = Visual.selection_style(self)
            start, end = max(0, start - offset), min(len(line), end - offset)
            if start < end:
                line = line.stylize(selection_style, start, end)
                cache_key = None

        strip = Strip(
            line.render_segments(visual_style), cell_length=line.cell_length
        )

        if cache_key is not None:
            self._terminal_render_cache[cache_key] = strip

        strip = strip.crop(x, x + width)
        strip = strip.adjust_cell_length(
            width, rich_style + row.padding_style
        )
        strip = strip.apply_offsets(x + offset, line_no)

        return strip

    async def _reset_escaping(self) -> None:
        if self._escaping:
            await self.write_process_stdin(self.state.key_escape())
        self._escaping = False

    def consumes_own_key(self, key: str) -> bool:
        return key == "escape"

    def check_consume_key(self, key: str, character: str | None = None) -> bool:
        # Escape belongs to the child process / double-tap blur, not to an
        # ancestor's priority jump, cancellation or unmaximize binding.
        return self.consumes_own_key(key) or super().check_consume_key(key, character)

    @on(events.Key)
    async def on_key(self, event: events.Key):
        event.prevent_default()
        event.stop()

        if event.key == "escape":
            if self._escaping:
                if monotonic() < self._escape_time + ESCAPE_TAP_DURATION:
                    self.blur()
                    self._escaping = False
                    return
                else:
                    await self.write_process_stdin(self.state.key_escape())
            else:
                self._escaping = True
                self._escape_time = monotonic()
                self._escape_reset_timer = self.set_timer(
                    ESCAPE_TAP_DURATION, self._reset_escaping
                )
                return
        else:
            await self._reset_escaping()
            if self._escape_reset_timer is not None:
                self._escape_reset_timer.stop()

        if (stdin := self.state.key_to_stdin(event.key, event.character)) is not None:
            await self.write_process_stdin(stdin)

    @property
    def allow_select(self) -> bool:
        return self.is_finalized or not self._alternate_screen

    def _encode_mouse_event_sgr(self, event: events.MouseEvent) -> str:
        x = int(event.x)
        y = int(event.y)

        if isinstance(event, events.MouseMove):
            button = event.button + 32 if event.button else 35
        else:
            button = event.button - 1
            if button >= 4:
                button = button - 4 + 128
            if event.shift:
                button += 4
            if event.meta:
                button += 8
            if event.ctrl:
                button += 16

        if isinstance(event, events.MouseDown):
            final_character = "M"
        elif isinstance(event, events.MouseUp):
            button = 0
            final_character = "m"
        else:
            final_character = "M"
        mouse_stdin = f"\x1b[<{button};{x + 1};{y + 1}{final_character}"
        return mouse_stdin

    @on(events.MouseMove)
    async def on_mouse_move(self, event: events.MouseMove) -> None:
        if self.is_finalized:
            return
        if (mouse_tracking := self.state.mouse_tracking) is None:
            return
        if mouse_tracking.tracks_move(event.button):
            await self._handle_mouse_event(event)
            event.prevent_default()
            event.stop()

    @on(events.MouseDown)
    @on(events.MouseUp)
    async def on_mouse_button(self, event: events.MouseUp | events.MouseDown) -> None:
        if self.is_finalized:
            return
        if self.state.mouse_tracking is None:
            return
        await self._handle_mouse_event(event)
        event.prevent_default()
        event.stop()

    async def _handle_mouse_event(self, event: events.MouseEvent) -> None:
        if (mouse_tracking := self.state.mouse_tracking) is None:
            return
        # TODO: Other mouse tracking formats
        match mouse_tracking.format:
            case "sgr":
                await self.write_process_stdin(self._encode_mouse_event_sgr(event))

    @on(events.Paste)
    async def on_paste(self, event: events.Paste) -> None:
        await self.paste(event.text)

    async def paste(self, text: str) -> None:
        if self.state.bracketed_paste:
            await self.write_process_stdin(f"\x1b[200~{text}\x1b[201~")
        else:
            await self.write_process_stdin(text)

    async def write_process_stdin(self, input: str) -> None:
        if self._write_to_stdin is not None:
            await self._write_to_stdin(input)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.scrollbar_size_vertical = self.styles.scrollbar_size_horizontal = 0


class ExecutionTerminal(Terminal):
    """A terminal widget backed by a ``TerminalExecution`` whose size follows this widget."""

    def resize_process(self, width: int, height: int) -> None:
        self.execution.update_size(width, height)


if __name__ == "__main__":
    from textual.app import App, ComposeResult

    TEST = (
        "\033[31mThis is red text\033[0m\n"
        "\033[32mThis is green text\033[0m\n"
        "\033[33mThis is yellow text\033[0m\n"
        "\033[34mThis is blue text\033[0m\n"
        "\033[35mThis is magenta text\033[0m\n"
        "\033[36mThis is cyan text\033[0m\n"
        "\033[1mThis is bold text\033[0m\n"
        "\033[4mThis is underlined text\033[0m\n"
        "\033[1;31mThis is bold red text\033[0m\n"
        "\033[42mThis has a green background\033[0m\n"
        "\033[97;44mWhite text on blue background\033[0m"
    )

    class TApp(App):
        def compose(self) -> ComposeResult:
            yield Terminal()

        @on(events.Mount)
        def on_mount(self) -> None:
            terminal = self.query_one(Terminal)
            terminal.write(TEST)

    app = TApp()
    app.run()
