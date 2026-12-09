from dataclasses import dataclass
from typing import Iterable

from textual.content import Content

from toad.menus import FocusBlockCommand, InterruptCommand, MenuCommand
from toad.native_style import (
    AutoHeight,
    FillWidth,
    NoScrollbars,
    RightPadding,
    SpacedAround,
)
from toad.widgets.terminal import Terminal
from textual.events import Mount
from textual import on


class ShellTerminal(
    RightPadding,
    SpacedAround,
    NoScrollbars,
    FillWidth,
    AutoHeight,
    Terminal,
):
    """Subclass of Terminal used in the Shell view."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.overflow_x = self.styles.overflow_y = "scroll"

    @dataclass
    class Terminate(Terminal.TerminalMessage):
        terminal: ShellTerminal

    @dataclass
    class Interrupt(Terminal.TerminalMessage):
        terminal: ShellTerminal

    @dataclass
    class Resized(Terminal.TerminalMessage):
        """The shell's pty follows this terminal's size."""

        terminal: ShellTerminal
        width: int
        height: int

    def resize_process(self, width: int, height: int) -> None:
        self.post_message(self.Resized(self, width, height))

    def get_block_menu(self) -> Iterable[MenuCommand]:
        if not self.is_finalized:
            yield InterruptCommand()
            yield FocusBlockCommand(self)

    def get_clipboard_text(self) -> str:
        return "\n".join(line.content.plain for line in self.state.buffer.lines)

    @on(Mount)
    def on_mount(self) -> None:
        self.border_title = Content(self.name)
