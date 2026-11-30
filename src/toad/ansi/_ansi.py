from __future__ import annotations

import io
import re
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import accumulate
from typing import ClassVar, Literal, NamedTuple

import rich.repr
from agent_comms.nominal.declared_family import DeclaredFamily
from rich.cells import chop_cells
from rich.color import Color
from rich.style import Style
from rich.text import Span, Text

from toad.ansi._ansi_colors import ANSI_COLORS
from toad.ansi._control_codes import CONTROL_CODES
from toad.ansi._keys import CURSOR_KEYS_APPLICATION, TERMINAL_KEY_MAP
from toad.ansi._sgr_styles import SGR_STYLES
from toad.ansi._stream_parser import (
    ParseResult,
    Pattern,
    PatternCheck,
    StreamParser,
)
from toad.dec import CHARSET_MAP


def character_range(start: int, end: int) -> frozenset:
    """Build a set of characters between to code-points.

    Args:
        start: Start codepoint.
        end: End codepoint (inclusive)

    Returns:
        A frozenset of the characters..
    """
    return frozenset(map(chr, range(start, end + 1)))


class DEC(NamedTuple):
    slot: int
    character_set: str


class DECInvoke(NamedTuple):
    gl: int | None = None
    gr: int | None = None
    shift: int | None = None

    def apply_slots(self, owner: DECState) -> None:
        """Apply GL or GR slot selection from this DEC invocation onto the DEC state."""
        if self.gl is not None:
            owner.gl_slot = self.gl
        elif self.gr is not None:
            owner.gr_slot = self.gr


class EscapeSequence(DeclaredFamily, affix="Sequence"):
    """External ESC introducer declarations own sequence consumption."""

    @classmethod
    @abstractmethod
    def read(cls, introducer: str) -> PatternCheck:
        """Read the remainder after the already decoded introducer."""


class ControlSequence(EscapeSequence, declared_name="["):
    FINAL = character_range(0x40, 0x7E)

    @classmethod
    def read(cls, introducer: str) -> PatternCheck:
        text = io.StringIO()
        text.write(introducer)
        while (character := (yield)) not in cls.FINAL:
            text.write(character)
        text.write(character)
        return "csi", text.getvalue()


class TerminatedSequence(EscapeSequence):
    terminators = frozenset({"\x9c"})

    @property
    @abstractmethod
    def token_name(self) -> str:
        """Parser token kind for this external sequence."""

    @classmethod
    def read(cls, introducer: str) -> PatternCheck:
        text = io.StringIO()
        text.write(introducer)
        escaped = False
        while True:
            character = yield
            if character in cls.terminators:
                break
            if escaped:
                if character == "\\":
                    break
                text.write("\x1b")
            escaped = character == "\x1b"
            if not escaped:
                text.write(character)
        return cls.token_name, text.getvalue()


class OperatingSystemSequence(TerminatedSequence, declared_name="]"):
    terminators = frozenset({"\x07", "\x9c"})
    token_name = "osc"


class DeviceControlSequence(TerminatedSequence, declared_name="P"):
    token_name = "dcs"


class DesignateSequence(EscapeSequence):
    FINAL = character_range(0x30, 0x7E)

    slot: ClassVar[int]
    """DEC character-set slot each member declares."""

    @classmethod
    def read(cls, introducer: str) -> PatternCheck:
        character = yield
        if character not in cls.FINAL:
            return False
        return "dec", introducer + character


class G0Sequence(DesignateSequence, declared_name="("):
    slot = 0


class G1Sequence(DesignateSequence, declared_name=")"):
    slot = 1


class G2Sequence(DesignateSequence, declared_name="*"):
    slot = 2


class G3Sequence(DesignateSequence, declared_name="+"):
    slot = 3


class G1RightSequence(DesignateSequence, declared_name="-"):
    slot = 1


class G2RightSequence(DesignateSequence, declared_name="."):
    slot = 2


class G3RightSequence(DesignateSequence, declared_name="/"):
    slot = 3


class InvokeSequence(EscapeSequence):
    invocation: ClassVar[DECInvoke]
    """The character-set invocation each member declares."""

    @classmethod
    def read(cls, introducer: str) -> PatternCheck:
        return "dec_invoke", introducer
        yield


class G2LeftSequence(InvokeSequence, declared_name="n"):
    invocation = DECInvoke(gl=2)


class G3LeftSequence(InvokeSequence, declared_name="o"):
    invocation = DECInvoke(gl=3)


class G1IntoRightSequence(InvokeSequence, declared_name="~"):
    invocation = DECInvoke(gr=1)


class G2IntoRightSequence(InvokeSequence, declared_name="}"):
    invocation = DECInvoke(gr=2)


class G3IntoRightSequence(InvokeSequence, declared_name="|"):
    invocation = DECInvoke(gr=3)


class ShiftG2Sequence(InvokeSequence, declared_name="N"):
    invocation = DECInvoke(shift=2)


class ShiftG3Sequence(InvokeSequence, declared_name="O"):
    invocation = DECInvoke(shift=3)


class SingleCharacterSequence(EscapeSequence):
    @property
    @abstractmethod
    def token_name(self) -> str:
        """Parser token kind for the one-character payload."""

    @classmethod
    def read(cls, introducer: str) -> PatternCheck:
        return cls.token_name, introducer + (yield)


class LineAttributeSequence(SingleCharacterSequence, declared_name="#"):
    token_name = "la"


class Iso2022Sequence(SingleCharacterSequence, declared_name=" "):
    token_name = "sp"


class FEPattern(Pattern):
    def check(self) -> PatternCheck:
        character = yield
        try:
            sequence = EscapeSequence.member_named(character)
        except ValueError:
            return "control", character
        return (yield from sequence.read(character))


class ANSIParser(StreamParser[tuple[str, str]]):
    """Parse a stream of text containing escape sequences in to logical tokens."""

    def parse(self) -> ParseResult:
        NEW_LINE = "\n"
        CARRIAGE_RETURN = "\r"
        ESCAPE = "\x1b"
        BACKSPACE = "\x08"

        while True:
            token = yield self.read_until(NEW_LINE, CARRIAGE_RETURN, ESCAPE, BACKSPACE)
            yield from token.dispatch_ansi(
                self.emit, lambda: self.read_patterns("\x1b", fe=FEPattern())
            )


type ClearType = Literal["cursor_to_end", "cursor_to_beginning", "screen", "scrollback"]


class ANSICommand(ABC):
    """A decoded terminal operation owns its effect."""

    __slots__ = ()
    async def apply_hidden(self, owner: TerminalState) -> None:
        """Apply this command when visible terminal output is hidden."""
        await self.apply(owner)

    @abstractmethod
    async def apply(self, state: TerminalState) -> None:
        """Apply this operation to the current terminal."""


class VisibleOnlyANSICommand(ANSICommand):
    """ANSICommand skipped while visible terminal output is hidden."""

    async def apply_hidden(self, owner: TerminalState) -> None:
        pass


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSIContent(VisibleOnlyANSICommand):
    """Content to be written to the terminal."""

    text: str

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.text

    async def apply(self, state: TerminalState) -> None:
        text = self.text
        buffer = state.buffer
        folded_lines = buffer.folded_lines
        while buffer.cursor_line >= len(folded_lines):
            state.add_line(buffer, Text())
        folded_line = folded_lines[buffer.cursor_line]
        line_no = folded_line.line_no
        line = buffer.lines[line_no]

        cursor_line_offset = state.get_cursor_line_offset(buffer)
        line_content = line.content
        if cursor_line_offset > len(line_content):
            line_content = state._expand_content(
                line_content, cursor_line_offset, line.style
            )
        content = Text.styled(
            state.dec_state.translate(text),
            state.style,
        )
        if state.replace_mode:
            updated_line = Text.assemble(
                line_content[:cursor_line_offset],
                content,
                line_content[cursor_line_offset + len(content) :],
            )
        else:
            updated_line = Text.assemble(
                line_content[:cursor_line_offset],
                content,
                line_content[cursor_line_offset:],
            )
        state.update_line(buffer, line_no, updated_line)
        buffer.update_cursor(line_no, cursor_line_offset + len(content))
        buffer.updates = state.advance_updates()


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSICursor(VisibleOnlyANSICommand):
    """Represents a single operation on the ANSI output.

    All values may be `None` meaning "not set".
    """

    delta_x: int | None = None
    """Relative x change."""
    delta_y: int | None = None
    """Relative y change."""
    absolute_x: int | None = None
    """Replace x."""
    absolute_y: int | None = None
    """Replace y."""
    erase: bool = False
    """Erase (replace with spaces)?"""
    clear_range: tuple[int | None, int | None] | None = None
    """Replace range (slice like)."""
    relative: bool = False
    """Should replace be relative (`False`) or absolute (`True`)"""
    update_background: bool = False
    """Optional style for remaining line."""
    auto_scroll: bool = False
    """Perform a scroll with the movement?"""

    def __rich_repr__(self) -> rich.repr.Result:
        yield "delta_x", self.delta_x, None
        yield "delta_y", self.delta_y, None
        yield "absolute_x", self.absolute_x, None
        yield "absolute_y", self.absolute_y, None
        yield "erase", self.erase, False
        yield "clear_range", self.clear_range, None
        yield "relative", self.relative, False
        yield "update_background", self.update_background, False
        yield "auto_scroll", self.auto_scroll, False

    @lru_cache(maxsize=1024)
    def get_clear_offsets(
        self, cursor_offset: int, line_length: int
    ) -> tuple[int, int]:
        """Get replace offsets.

        Args:
            cursor_offset: Current cursor offset.
            line_length: Length of line.

        Returns:
            A pair of offsets (inclusive).
        """
        assert self.clear_range is not None, (
            "Only call this if the replace attribute has a value"
        )
        replace_start, replace_end = self.clear_range
        if replace_start is None:
            replace_start = cursor_offset
        if replace_end is None:
            replace_end = cursor_offset
        if replace_start < 0:
            replace_start = line_length + replace_start
        if replace_end < 0:
            replace_end = line_length + replace_end
        if self.relative:
            return (cursor_offset + replace_start, cursor_offset + replace_end)
        else:
            return (replace_start, replace_end)

    async def apply(self, state: TerminalState) -> None:
        delta_x = self.delta_x
        delta_y = self.delta_y
        absolute_x = self.absolute_x
        absolute_y = self.absolute_y
        erase = self.erase
        clear_range = self.clear_range
        _relative = self.relative
        update_background = self.update_background
        auto_scroll = self.auto_scroll
        buffer = state.buffer
        folded_lines = buffer.folded_lines
        while buffer.cursor_line >= len(folded_lines):
            state.add_line(buffer, Text())

        if auto_scroll and delta_y is not None:
            margins = buffer.scroll_margin.get_line_range(state.height)
            margin_top, margin_bottom = margins

            screen_cursor_line = buffer.cursor_line - state.screen_start_line_no

            if screen_cursor_line >= margin_top and screen_cursor_line <= margin_bottom:
                start_line_no = state.screen_start_line_no

                scroll_cursor = screen_cursor_line + delta_y
                if scroll_cursor > (start_line_no + margin_bottom):
                    state.scroll_buffer(-1, 1)
                    return
                elif scroll_cursor < (start_line_no + margin_top):
                    state.scroll_buffer(+1, 1)
                    return

        folded_line = folded_lines[buffer.cursor_line]
        previous_content = folded_line.content
        line = buffer.lines[folded_line.line_no]
        if update_background:
            line.style = state.style

        if clear_range is not None:
            cursor_line_offset = state.get_cursor_line_offset(buffer)

            line_content = line.content
            if cursor_line_offset > len(line.content):
                line_content = state._expand_content(
                    line.content, cursor_line_offset, line.style
                )

            # Start and end replace are *inclusive*
            clear_start, clear_end = self.get_clear_offsets(
                cursor_line_offset, len(line_content)
            )

            before_clear = line_content[:clear_start]
            after_clear = line_content[clear_end + 1 :]

            if erase:
                # Range is remove
                updated_line = Text.assemble(
                    before_clear,
                    after_clear,
                )
                state.update_line(buffer, folded_line.line_no, updated_line)
            else:
                # Range is replaced with spaces
                blank_width = clear_end - clear_start + 1

                updated_line = Text.assemble(
                    before_clear,
                    Text.styled(" " * blank_width, state.style),
                    after_clear,
                )
                state.update_line(buffer, folded_line.line_no, updated_line)

        if previous_content != folded_line.content:
            buffer.updates = state.advance_updates()

        if delta_x is not None:
            buffer.cursor_offset = max(0, min(buffer.cursor_offset + delta_x, state.width - 1))
            buffer.update_line(buffer.cursor_line)
        if absolute_x is not None:
            buffer.cursor_offset = max(0, min(absolute_x, state.width - 1))
            buffer.update_line(buffer.cursor_line)

        current_cursor_line = buffer.cursor_line
        if delta_y is not None:
            buffer.update_line(buffer.cursor_line)
            buffer.cursor_line = max(
                state.screen_start_line_no, buffer.cursor_line + delta_y
            )
            buffer.update_line(buffer.cursor_line)
        if absolute_y is not None:
            buffer.update_line(buffer.cursor_line)
            if buffer.name == "scrollback":
                buffer.cursor_line = state.screen_start_line_no + max(0, absolute_y)
            else:
                buffer.cursor_line = max(0, absolute_y)
            buffer.update_line(buffer.cursor_line)

        if current_cursor_line != buffer.cursor_line:
            # Simplify when the cursor moves away from the current line
            line.simplify()
            state._line_updated(buffer, current_cursor_line)
            state._line_updated(buffer, buffer.cursor_line)


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSINewLine(ANSICommand):
    """New line (diffrent in alternate buffer)"""

    async def apply(self, state: TerminalState) -> None:
        command = (
            ANSICursor(delta_y=1, auto_scroll=True)
            if state.alternate_screen
            else ANSICursor(delta_y=1, absolute_x=0)
        )
        await command.apply(state)


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSIStyle(ANSICommand):
    """Update style."""

    style: Style

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.style

    async def apply(self, state: TerminalState) -> None:
        style = self.style
        state.style = style


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSIClear(ANSICommand):
    """Enumeration for clearing the 'screen'."""

    clear: ClearType

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.clear

    async def apply(self, state: TerminalState) -> None:
        clear = self.clear
        state.clear_buffer(clear)


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSIScrollMargin(ANSICommand):
    """Set the scroll margin."""

    top: int | None = None
    bottom: int | None = None

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.top
        yield self.bottom

    async def apply(self, state: TerminalState) -> None:
        top = self.top
        bottom = self.bottom
        state.buffer.scroll_margin = ScrollMargin(top, bottom)
        # Setting the scroll margins moves the cursor to (1, 1)
        buffer = state.buffer
        state._line_updated(buffer, buffer.cursor_line)
        buffer.cursor_line = 0
        buffer.cursor_offset = 0
        state._line_updated(buffer, buffer.cursor_line)


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSIScroll(ANSICommand):
    """Scroll buffer."""

    direction: Literal[+1, -1]
    lines: int

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.direction
        yield self.lines

    async def apply(self, state: TerminalState) -> None:
        direction = self.direction
        lines = self.lines
        state.scroll_buffer(direction, lines)


MOUSE_TRACKING_MODES = Literal["button", "drag", "all"]
MOUSE_FORMAT = Literal["normal", "utf8", "sgr", "urxvt"]


# Not technically part of the terminal protocol
@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSIWorkingDirectory(ANSICommand):
    """Working directory changed"""

    path: str

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.path

    async def apply(self, state: TerminalState) -> None:
        path = self.path
        state.current_directory = path


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSICharacterSet(ANSICommand):
    """Updated character set state."""

    dec: DEC | None = None
    dec_invoke: DECInvoke | None = None

    async def apply(self, state: TerminalState) -> None:
        dec = self.dec
        dec_invoke = self.dec_invoke
        state.dec_state.update(dec, dec_invoke)


@rich.repr.auto
@dataclass(frozen=True, slots=True)
class ANSICursorPositionRequest(ANSICommand):
    pass

    async def apply(self, state: TerminalState) -> None:
        row = state.buffer.cursor_line + 1
        column = state.buffer.cursor_offset + 1
        await state.write_stdin(f"\x1b[{row};{column}R")


class TerminalMode(DeclaredFamily, affix="Mode"):
    """One externally numbered mode; shared boundary decoding and application."""

    private: ClassVar[bool] = True

    @classmethod
    def parse(cls, sequence: str) -> tuple[SetMode, ...] | None:
        if not sequence.endswith(("h", "l")):
            return None
        match = re.fullmatch(r"\[(\??)([0-9;]+)([hl])", sequence)
        if match is None:
            return None
        private, numbers, operation = match.groups()
        commands = []
        for number in numbers.split(";"):
            try:
                mode = cls.member_named(number)
            except ValueError:
                continue  # Unrecognized external modes have no effect.
            if mode.private == bool(private):
                commands.append(mode.command(operation == "h"))
        return tuple(commands)

    @classmethod
    @lru_cache(maxsize=128)
    def command(cls, enabled: bool) -> SetMode:
        return SetMode(cls, enabled)

    @classmethod
    def apply(cls, state: TerminalState, enabled: bool) -> None:
        cls.change(state, enabled)
        state.advance_updates()

    @classmethod
    @abstractmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        """Change the mode's owned state."""


@dataclass(frozen=True, slots=True)
class SetMode(ANSICommand):
    mode: type[TerminalMode]
    enabled: bool

    async def apply(self, state: TerminalState) -> None:
        self.mode.apply(state, self.enabled)


class ShowCursorMode(TerminalMode, declared_name="25"):
    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        if state.show_cursor != enabled:
            state.buffer.update_line(state.buffer.cursor_line)
        state.show_cursor = enabled


class AlternateScreenMode(TerminalMode, declared_name="1049"):
    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        if state.alternate_screen != enabled:
            state.scrollback_buffer.update_all()
            state.alternate_buffer.update_all()
        state.alternate_screen = enabled


class BracketedPasteMode(TerminalMode, declared_name="2004"):
    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        state.bracketed_paste = enabled


class CursorBlinkMode(TerminalMode, declared_name="12"):
    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        state.cursor_blink = enabled


class CursorKeysMode(TerminalMode, declared_name="1"):
    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        state.cursor_keys = enabled


class AutoWrapMode(TerminalMode, declared_name="7"):
    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        state.auto_wrap = enabled


class InsertMode(TerminalMode, declared_name="4"):
    private = False

    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        state.replace_mode = not enabled


class MouseMode(TerminalMode):
    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        cls.update(state.ensure_mouse_tracking(), enabled)

    @classmethod
    @abstractmethod
    def update(cls, mouse: MouseTracking, enabled: bool) -> None:
        """Update this mouse capability."""


class MouseTrackingMode(TerminalMode):
    @property
    @abstractmethod
    def tracking(self) -> MOUSE_TRACKING_MODES:
        """External tracking policy owned by the declaration."""

    @classmethod
    def change(cls, state: TerminalState, enabled: bool) -> None:
        if not enabled:
            state.mouse_tracking = None
        else:
            state.ensure_mouse_tracking().tracking = cls.tracking


class MouseButtonMode(MouseTrackingMode, declared_name="1000"):
    tracking = "button"


class MouseDragMode(MouseTrackingMode, declared_name="1002"):
    tracking = "drag"


class MouseAnyEventMode(MouseTrackingMode, declared_name="1003"):
    tracking = "all"


class MouseSgrMode(MouseMode, declared_name="1006"):
    @classmethod
    def update(cls, mouse: MouseTracking, enabled: bool) -> None:
        mouse.format = "sgr" if enabled else "normal"


class MouseUrxvtMode(MouseMode, declared_name="1015"):
    @classmethod
    def update(cls, mouse: MouseTracking, enabled: bool) -> None:
        mouse.format = "urxvt" if enabled else "normal"


class FocusEventsMode(MouseMode, declared_name="1004"):
    @classmethod
    def update(cls, mouse: MouseTracking, enabled: bool) -> None:
        mouse.focus_events = enabled


class AlternateScrollMode(MouseMode, declared_name="1007"):
    @classmethod
    def update(cls, mouse: MouseTracking, enabled: bool) -> None:
        mouse.alternate_scroll = enabled


class ANSIStream:
    def __init__(self) -> None:
        self.parser = ANSIParser()
        self.style = Style.null()

    @classmethod
    @lru_cache(maxsize=1024)
    def _parse_sgr(cls, sgr: str) -> Style | None:
        """Parse a SGR (Select Graphics Rendition) code in to a Style instance,
        or `None` to indicate a reset.

        Args:
            sgr: SGR sequence.

        Returns:
            A Visual Style, or `None`.
        """
        codes = [
            code if code < 255 else 255
            for code in map(int, [sgr_code or "0" for sgr_code in sgr.split(";")])
        ]
        style = Style.null()
        while codes:
            match codes:
                case [38, 2, red, green, blue, *codes]:
                    # Foreground RGB
                    style += Style(color=Color.from_rgb(red, green, blue))
                case [48, 2, red, green, blue, *codes]:
                    # Background RGB
                    style += Style(bgcolor=Color.from_rgb(red, green, blue))
                case [38, 5, ansi_color, *codes]:
                    # Foreground ANSI
                    style += Style(color=ANSI_COLORS[ansi_color])
                case [48, 5, ansi_color, *codes]:
                    # Background ANSI
                    style += Style(bgcolor=ANSI_COLORS[ansi_color])
                case [0, *codes]:
                    # reset
                    return None
                case [code, *codes]:
                    if sgr_style := SGR_STYLES.get(code):
                        style += sgr_style

        return style

    def feed(self, text: str) -> Iterable[ANSICommand]:
        """Feed text potentially containing ANSI sequences, and parse in to
        an iterable of ansi commands.

        Args:
            text: Text to feed.

        Yields:
            `ANSICommand` instances.
        """

        for token in self.parser.feed(text):
            yield from self.on_token(token)

    ANSI_SEPARATORS = {
        "\n": ANSICursor(delta_y=+1, absolute_x=0),
        "\r": ANSICursor(absolute_x=0),
        "\x08": ANSICursor(delta_x=-1),
    }
    CLEAR_LINE_CURSOR_TO_END = ANSICursor(
        clear_range=(None, -1), erase=True, update_background=True
    )
    CLEAR_LINE_CURSOR_TO_BEGINNING = ANSICursor(
        clear_range=(0, None), erase=True, update_background=True
    )
    CLEAR_LINE = ANSICursor(clear_range=(0, -1), erase=True, update_background=True)
    CLEAR_SCREEN_CURSOR_TO_END = ANSIClear("cursor_to_end")
    CLEAR_SCREEN_CURSOR_TO_BEGINNING = ANSIClear("cursor_to_beginning")
    CLEAR_SCREEN = ANSIClear("screen")
    CLEAR_SCREEN_SCROLLBACK = ANSIClear("scrollback")

    @classmethod
    @lru_cache(maxsize=1024)
    def _parse_csi(cls, csi: str) -> ANSICommand | None:
        """Parse CSI sequence in to an ansi segment.

        Args:
            csi: CSI sequence.

        Returns:
            Ansi segment, or `None` if one couldn't be decoded.
        """

        if match := re.fullmatch(r"\[(\d+)?(?:;)?(\d*)?(\w)", csi):
            match_groups = match.groups(default="")
            match match_groups:
                case [lines, _, "A"]:
                    # CUU - Cursor Up: ESC[nA
                    return ANSICursor(delta_y=-int(lines or 1))
                case [lines, _, "B"]:
                    # CUD - Cursor Down: ESC[nB
                    return ANSICursor(delta_y=+int(lines or 1))
                case [cells, _, "C"]:
                    # CUF - Cursor Forward: ESC[nC
                    return ANSICursor(delta_x=+int(cells or 1))
                case [cells, _, "D"]:
                    # CUB - Cursor Back: ESC[nD
                    return ANSICursor(delta_x=-int(cells or 1))
                case [lines, _, "E"]:
                    # CNL - Cursor Next Line: ESC[nE
                    return ANSICursor(absolute_x=0, delta_y=+int(lines or 1))
                case [lines, _, "F"]:
                    # CPL - Cursor Previous Line: ESC[nF
                    return ANSICursor(absolute_x=0, delta_y=-int(lines or 1))
                case [cells, _, "G"]:
                    # CHA - Cursor Horizontal Absolute: ESC[nG
                    return ANSICursor(absolute_x=+int(cells or 1) - 1)
                case [row, column, "H" | "f"]:
                    # CUP - Cursor Position: ESC[n;mH
                    # HVP - Horizontal Vertical Position: ESC[n;mf
                    return ANSICursor(
                        absolute_x=int(column or 1) - 1,
                        absolute_y=int(row or 1) - 1,
                    )
                case [characters, _, "P"]:
                    return ANSICursor(
                        clear_range=(0, int(characters or 1) - 1),
                        relative=True,
                        erase=True,
                    )
                case [lines, _, "S"]:
                    return ANSIScroll(-1, int(lines))
                case [lines, _, "T"]:
                    return ANSIScroll(+1, int(lines))
                case [row, _, "d"]:
                    # VPA - Vertical Position Absolute: ESC[nd
                    return ANSICursor(absolute_y=int(row or 1) - 1)
                case [characters, _, "X"]:
                    return ANSICursor(
                        clear_range=(0, int(characters or 1) - 1),
                        relative=True,
                        erase=False,
                    )
                case ["0" | "", _, "J"]:
                    return cls.CLEAR_SCREEN_CURSOR_TO_END
                case ["1", _, "J"]:
                    return cls.CLEAR_SCREEN_CURSOR_TO_BEGINNING
                case ["2", _, "J"]:
                    return cls.CLEAR_SCREEN
                case ["3", _, "J"]:
                    return cls.CLEAR_SCREEN_SCROLLBACK
                case ["0" | "", _, "K"]:
                    return cls.CLEAR_LINE_CURSOR_TO_END
                case ["1", _, "K"]:
                    return cls.CLEAR_LINE_CURSOR_TO_BEGINNING
                case ["2", _, "K"]:
                    return cls.CLEAR_LINE
                case [top, bottom, "r"]:
                    return ANSIScrollMargin(
                        int(top or "1") - 1 if top else None,
                        int(bottom or "1") - 1 if top else None,
                    )
                case ["6", _, "n"]:
                    return ANSICursorPositionRequest()

                case _:
                    return None

        return None

    def on_token(self, token: tuple[str, str]) -> Iterable[ANSICommand]:
        match token:
            case ["separator", separator]:
                if separator == "\n":
                    yield ANSINewLine()
                else:
                    yield self.ANSI_SEPARATORS[separator]

            case ["osc", osc]:
                match osc[1:].split(";"):
                    case ["8", *_, link]:
                        self.style += Style(link=link or None)
                    case ["2025", current_directory, *_]:
                        yield ANSIWorkingDirectory(current_directory)

            case ["csi", csi]:
                if csi.endswith("m"):
                    if (sgr_style := self._parse_sgr(csi[1:-1])) is None:
                        self.style = Style.null()
                    else:
                        self.style += sgr_style
                        # Special case to use widget background rather
                        # than theme background
                        if (
                            sgr_style.bgcolor is not None
                            and sgr_style.bgcolor.is_default
                        ):
                            self.style = (
                                Style(color=self.style.color)
                                + sgr_style.without_color
                            )
                    yield ANSIStyle(self.style)
                else:
                    modes = TerminalMode.parse(csi)
                    if modes is not None:
                        yield from modes
                    elif (ansi_segment := self._parse_csi(csi)) is not None:
                        yield ansi_segment

            case ["dec", dec]:
                slot, character_set = list(dec)
                yield ANSICharacterSet(
                    DEC(DesignateSequence.member_named(slot).slot, character_set)
                )

            case ["dec_invoke", dec_invoke]:
                yield ANSICharacterSet(
                    dec_invoke=InvokeSequence.member_named(dec_invoke[0]).invocation
                )

            case ["control", code]:
                if (control := CONTROL_CODES.get(code)) is not None:
                    if control == "ri":  # control code
                        yield ANSICursor(delta_y=-1, auto_scroll=True)
                    elif control == "ind":
                        yield ANSICursor(delta_y=+1, auto_scroll=True)

            case ["content", text]:
                yield ANSIContent(text)

            case _:
                return


class LineFold(NamedTuple):
    """A line from the terminal, folded for presentation."""

    line_no: int
    """The (unfolded) line number."""

    line_offset: int
    """The index of the folded line."""

    offset: int
    """The offset within the original line."""

    content: Text
    """The content."""

    updates: int = 0
    """Integer that increments on update."""


@dataclass
class LineRecord:
    """A single line in the terminal."""

    content: Text
    """The content."""

    style: Style = Style.null()
    """The style for the remaining line."""

    folds: list[LineFold] = field(default_factory=list)
    """Line "folds" for wrapped lines."""

    updates: int = 0
    """An integer used for caching."""

    def __post_init__(self) -> None:
        self.replace_content(self.content)

    def replace_content(self, content: Text) -> None:
        """Own mutable text and its span list, even when copying another line."""
        self.content = content.copy()

    def simplify(self) -> None:
        """Coalesce adjacent equal spans on this original line resource."""
        spans: list[Span] = []
        for span in self.content.spans:
            if spans and spans[-1].end == span.start and spans[-1].style == span.style:
                previous = spans[-1]
                spans[-1] = Span(previous.start, span.end, span.style)
            else:
                spans.append(span)
        self.content.spans = spans


@rich.repr.auto
class ScrollMargin(NamedTuple):
    """Margins at the top and bottom of a window that won't scroll."""

    top: int | None = None
    """Margin at the top (in lines), or `None` for no scroll margin set."""
    bottom: int | None = None
    """Margin at the bottom (in lines), or `None` for no scroll margin set."""

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.top
        yield self.bottom

    def get_line_range(self, height: int) -> tuple[int, int]:
        """Get the scrollable line range (inclusive).

        Args:
            height: terminal height.

        Returns:
            A tuple of the (exclusive) top and bottom line numbers that scroll.
        """
        return (
            self.top or 0,
            height - 1 if self.bottom is None else self.bottom,
        )


class BufferRepaint(ABC):
    """How a view repaints one buffer's band."""

    @abstractmethod
    def whole(self) -> None:
        """Repaint the buffer's whole band."""

    @abstractmethod
    def lines(self, line_numbers: set[int]) -> None:
        """Repaint these folded lines of the buffer, where they are in view."""


class TerminalRepaint(ABC):
    """How a view repaints a terminal's damage."""

    @abstractmethod
    def repaint_all(self) -> None:
        """Repaint the whole view."""

    @abstractmethod
    def buffer_repaints(self) -> tuple[BufferRepaint, BufferRepaint]:
        """The scrollback's and the alternate buffer's bands, in that order."""


class BufferDamage(ABC):
    """What writes changed in one buffer: all of it, or some of its folded lines."""

    @abstractmethod
    def record(self, line_numbers: Iterable[int]) -> None:
        """Add changed folded lines."""

    @abstractmethod
    def changes_anything(self) -> bool: ...

    @abstractmethod
    def repaint(self, band: BufferRepaint) -> None: ...

    @abstractmethod
    def paired(self, alternate: BufferDamage) -> TerminalDamage:
        """This scrollback damage with the alternate buffer's damage of the same write."""

    @abstractmethod
    def after_whole_scrollback(self, scrollback: WholeBuffer) -> TerminalDamage:
        """This alternate damage after a write that changed the whole scrollback."""


class WholeBuffer(BufferDamage):
    """The whole buffer changed (cleared, resized, or a mode switched); line updates add nothing."""

    def record(self, line_numbers: Iterable[int]) -> None:
        """Already whole."""

    def changes_anything(self) -> bool:
        return True

    def repaint(self, band: BufferRepaint) -> None:
        band.whole()

    def paired(self, alternate: BufferDamage) -> TerminalDamage:
        return alternate.after_whole_scrollback(self)

    def after_whole_scrollback(self, scrollback: WholeBuffer) -> TerminalDamage:
        return WholeTerminal()


@dataclass
class ChangedLines(BufferDamage):
    """These folded lines changed; collected in place during one write."""

    lines: set[int] = field(default_factory=set)

    def record(self, line_numbers: Iterable[int]) -> None:
        self.lines.update(line_numbers)

    def changes_anything(self) -> bool:
        return bool(self.lines)

    def repaint(self, band: BufferRepaint) -> None:
        band.lines(self.lines)

    def paired(self, alternate: BufferDamage) -> TerminalDamage:
        return BufferDamages(self, alternate)

    def after_whole_scrollback(self, scrollback: WholeBuffer) -> TerminalDamage:
        return BufferDamages(scrollback, self)


class TerminalDamage(ABC):
    """What a write changed across a terminal's two buffers."""

    @abstractmethod
    def changes_anything(self) -> bool: ...

    @abstractmethod
    def repaint(self, view: TerminalRepaint) -> None: ...


class WholeTerminal(TerminalDamage):
    """Both buffers changed whole, or a view (newly attached, finalized) shows the state afresh."""

    def changes_anything(self) -> bool:
        return True

    def repaint(self, view: TerminalRepaint) -> None:
        view.repaint_all()


@dataclass(frozen=True)
class BufferDamages(TerminalDamage):
    """Each buffer's own damage, at least one of them a set of lines."""

    scrollback: BufferDamage
    alternate: BufferDamage

    def changes_anything(self) -> bool:
        return self.scrollback.changes_anything() or self.alternate.changes_anything()

    def repaint(self, view: TerminalRepaint) -> None:
        scrollback, alternate = view.buffer_repaints()
        self.scrollback.repaint(scrollback)
        self.alternate.repaint(alternate)


@dataclass
class Buffer:
    """A terminal buffer (scrollback or alternate)"""

    name: str = "buffer"
    """Name of the buffer (debugging aid)."""
    lines: list[LineRecord] = field(default_factory=list)
    """unfolded lines."""
    line_to_fold: list[int] = field(default_factory=list)
    """An index from folded lines on to unfolded lines."""
    folded_lines: list[LineFold] = field(default_factory=list)
    """Folded lines."""
    scroll_margin: ScrollMargin = ScrollMargin(None, None)
    """Scroll margins"""
    cursor_line: int = 0
    """Folded line index."""
    cursor_offset: int = 0
    """Folded line offset."""
    max_line_width: int = 0
    """The longest line in the buffer."""
    updates: int = 0
    """Updates count (used in caching)."""
    _damage: BufferDamage = field(default_factory=WholeBuffer)

    @property
    def line_count(self) -> int:
        """Total number of lines."""
        return len(self.lines)

    @property
    def height(self) -> int:
        """Height of the buffer (number of folded lines)."""
        height = len(self.folded_lines)
        if (
            height == 1
            and not self.lines[-1].content.plain
            and self.name == "scrollback"
        ):
            height -= 1
        return height

    @property
    def last_line_no(self) -> int:
        """Index of last lines."""
        return len(self.lines) - 1

    @property
    def cursor(self) -> tuple[int, int]:
        """The cursor offset within the un-folded lines."""

        if self.cursor_line >= len(self.folded_lines):
            return (len(self.folded_lines), 0)
        cursor_folded_line = self.folded_lines[self.cursor_line]
        cursor_line_offset = cursor_folded_line.line_offset
        line_no = cursor_folded_line.line_no
        line = self.lines[line_no]
        position = 0
        for folded_line_offset, folded_line in enumerate(line.folds):
            if folded_line_offset == cursor_line_offset:
                position += self.cursor_offset
                break
            position += len(folded_line.content)

        return (line_no, position)

    @property
    def is_blank(self) -> bool:
        """Is this buffer blank (spaces in all lines)?"""
        return not any(
            (line.content.plain.strip() or line.content.spans) for line in self.lines
        )

    def update_cursor(self, line_no: int, cursor_line_offset: int) -> None:
        """Move the cursor to the given unfolded line and offset.

        Sets `cursor_line` and `cursor_offset`.

        Args:
            line_no: Unfolded line number.
            cursor_line_offset: Offset within the line.
        """
        line = self.lines[line_no]
        fold_line_start = self.line_to_fold[line_no]
        position = 0
        fold_offset = 0
        for fold_offset, fold in enumerate(line.folds):
            line_length = len(fold.content)
            if (
                cursor_line_offset >= position
                and cursor_line_offset < position + line_length
            ):
                self.cursor_line = fold_line_start + fold_offset
                self.cursor_offset = cursor_line_offset - position
                break
            position += line_length
        else:
            self.cursor_line = fold_line_start + len(line.folds) - 1
            self.cursor_offset = len(line.folds[-1].content)

    def update_line(self, line_no: int) -> None:
        """Record an updated folded line.

        Args:
            line_no: Folded line number to update.
        """
        self.update_lines((line_no,))

    def update_lines(self, line_numbers: Iterable[int]) -> None:
        """Accumulate folded damage; whole damage absorbs later line updates."""
        self._damage.record(line_numbers)

    def update_all(self) -> None:
        """Invalidate the complete buffer."""
        self._damage = WholeBuffer()

    def begin_updates(self) -> None:
        """Acquire this buffer's damage collection for one parser write."""
        self._damage = ChangedLines()

    def consume_updates(self) -> BufferDamage:
        """Transfer the collected damage; subsequent writes own a fresh collection."""
        damage, self._damage = self._damage, ChangedLines()
        return damage

    def clear(self, updates: int) -> None:
        """Clear the buffer to its initial state.

        Args:
            updates: the initial updates index.

        """
        del self.lines[:]
        del self.line_to_fold[:]
        del self.folded_lines[:]
        self.cursor_line = 0
        self.cursor_offset = 0
        self.max_line_width = 0
        self.updates = updates
        self.update_all()

    def remove_last_line(self) -> None:
        if not self.lines:
            return
        last_line_index = len(self.lines) - 1
        del self.lines[-1]
        del self.folded_lines[self.line_to_fold[last_line_index] :]
        del self.line_to_fold[last_line_index]
        self.updates += 1
        self.update_all()


@dataclass
class DECState:
    """The (somewhat bonkers) mechanism for switching characters sets pre-unicode."""

    slots: list[str] = field(default_factory=lambda: ["B", "B", "<", "0"])
    gl_slot: int = 0
    gr_slot: int = 2
    shift: int | None = None

    @property
    def gl(self) -> str:
        return self.slots[self.gl_slot]

    @property
    def gr(self) -> str:
        return self.slots[self.gr_slot]

    def update(self, dec: DEC | None, dec_invoke: DECInvoke | None) -> None:
        if dec is not None:
            self.slots[dec.slot] = dec.character_set
        elif dec_invoke is not None:
            if dec_invoke.shift:
                self.shift = dec_invoke.shift
            else:
                dec_invoke.apply_slots(self)

    def translate(self, text: str) -> str:
        translate_table: dict[int, str] | None
        first_character: str | None = None
        if self.shift is not None and (
            translate_table := CHARSET_MAP.get(self.slots[self.shift], None)
        ):
            first_character = text[0].translate(translate_table)
            self.shift = None

        if translate_table := CHARSET_MAP.get(self.gl, None):
            text = text.translate(translate_table)
        if first_character is None:
            return text
        return f"{first_character}{text}"


@dataclass
class MouseTracking:
    """The mouse tracking state."""

    tracking: MOUSE_TRACKING_MODES = "all"
    format: MOUSE_FORMAT = "normal"
    focus_events: bool = False
    alternate_scroll: bool = False

    def tracks_move(self, button: int) -> bool:
        """Whether a pointer move with ``button`` held should be reported."""
        return self.tracking == MouseAnyEventMode.tracking or (
            bool(button) and self.tracking == MouseDragMode.tracking
        )


@rich.repr.auto
class TerminalState:
    """ANSI buffers, modes and geometry, independent of their frontend."""

    DEFAULT_WIDTH: ClassVar[int] = 80
    DEFAULT_HEIGHT: ClassVar[int] = 24

    def __init__(
        self,
        write_stdin: Callable[[str], Awaitable],
        *,
        width: int = DEFAULT_WIDTH,
        height: int = DEFAULT_HEIGHT,
    ) -> None:
        """
        Args:
            width: Initial width.
            height: Initial height.
        """
        self._write_stdin = write_stdin

        self._ansi_stream = ANSIStream()
        """ANSI stream processor."""

        self.width = width
        """Width of the terminal."""
        self.height = height
        """Height of the terminal."""
        self.style = Style.null()
        """The current style."""
        self.show_cursor = True
        """Is the cursor visible?"""
        self.alternate_screen = False
        """Is the terminal in the alternate buffer state?"""
        self.bracketed_paste = False
        """Is bracketed pase enabled?"""
        self.cursor_blink = False
        """Should the cursor blink?"""
        self.cursor_keys = False
        """Is cursor keys application mode enabled?"""
        self.replace_mode = True
        """Should content replaces characters (`True`) or insert (`False`)?"""
        self.auto_wrap = True
        """Should content wrap?"""
        self.current_directory: str = ""
        """Current working directory."""
        self.scrollback_buffer = Buffer("scrollback")
        """Scrollbar buffer lines."""
        self.alternate_buffer = Buffer("alternate")
        """Alternate buffer lines."""
        self.dec_state = DECState()
        """The DEC (character set) state."""
        self.mouse_tracking: MouseTracking | None = None
        """The mouse tracking state."""

        self._updates: int = 0
        """Incrementing integer used in caching."""

    def __rich_repr__(self) -> rich.repr.Result:
        yield "width", self.width
        yield "height", self.height
        yield "style", self.style, Style.null()
        yield "show_cursor", self.show_cursor, True
        yield "alternate_screen", self.alternate_screen, False
        yield "bracketed_paste", self.bracketed_paste, False
        yield "cursor_blink", self.cursor_blink, False
        yield "replace_mode", self.replace_mode, True
        yield "auto_wrap", self.auto_wrap, True
        yield "dec_state", self.dec_state
        yield "mouse_tracking", self.mouse_tracking, None

    def bind_stdin(self, write_stdin: Callable[[str], Awaitable]) -> None:
        """Borrow the input operation currently consuming this ANSI resource."""
        self._write_stdin = write_stdin

    async def write_stdin(self, text: str) -> bool:
        if self._write_stdin is not None:
            return await self._write_stdin(text)
        return True

    @property
    def screen_start_line_no(self) -> int:
        return max(0, self.scrollback_buffer.height - self.height)

    @property
    def screen_end_line_no(self) -> int:
        return self.buffer.height

    @property
    def updates(self) -> int:
        """An integer that advanvces when the state is changed."""
        return self._updates

    @property
    def buffer(self) -> Buffer:
        """The buffer (scrollack or alternate)"""
        if self.alternate_screen:
            return self.alternate_buffer
        return self.scrollback_buffer

    @property
    def max_line_width(self) -> int | None:
        return self.scrollback_buffer.max_line_width

    def advance_updates(self) -> int:
        """Advance the `updates` integer and return it.

        Returns:
            int: Updates.
        """
        self._updates += 1
        return self._updates

    def update_size(self, width: int | None = None, height: int | None = None) -> None:
        """Update the dimensions of the terminal.

        Args:
            width: New width, or `None` for no change.
            height: New height, or `None` for no change.
        """
        previous_width = self.width
        if width is not None and width > 0:
            self.width = width
        if height is not None and height > 0:
            self.height = height

        if previous_width != self.width:
            self._reflow()

    def key_to_stdin(self, key: str, character: str | None) -> str | None:
        """Encode a decoded key using this terminal's current modes.

        This will depend on the terminal state.

        Args:
            key: The decoded key name.
            character: Its printable character, when supplied by the frontend.

        Returns:
            A string to be sent to stdin, or `None` if no key was produced.
        """
        if (
            self.cursor_keys
            and (sequence := CURSOR_KEYS_APPLICATION.get(key)) is not None
        ):
            return sequence

        if (mapped_key := TERMINAL_KEY_MAP.get(key)) is not None:
            return mapped_key
        if character:
            return character
        return None

    def key_escape(self) -> str:
        """Generate the escape sequence for the escape key.

        Returns:
            str: ANSI escape sequences.
        """
        return "\x1b"

    def _reflow(self) -> None:
        buffer = self.buffer
        if not buffer.lines:
            return

        buffer.update_all()
        # Unfolded cursor position
        cursor_line, cursor_offset = buffer.cursor

        buffer.folded_lines.clear()
        buffer.line_to_fold.clear()
        width = self.width

        for line_no, line_record in enumerate(buffer.lines):
            line_expanded_tabs = line_record.content.copy()
            line_expanded_tabs.expand_tabs(8)
            line_record.folds[:] = self._fold_line(line_no, line_expanded_tabs, width)
            line_record.updates = self.advance_updates()
            buffer.line_to_fold.append(len(buffer.folded_lines))
            buffer.folded_lines.extend(line_record.folds)

        # After reflow, we need to work out where the cursor is within the folded lines
        # cursor_line = min(cursor_line, len(buffer.lines) - 1)
        if cursor_line >= len(buffer.lines):
            buffer.cursor_line = len(buffer.lines)
            buffer.cursor_offset = 0
        else:
            line = buffer.lines[cursor_line]
            fold_cursor_line = buffer.line_to_fold[cursor_line]

            fold_cursor_offset = 0
            for fold in reversed(line.folds):
                if cursor_offset >= fold.offset:
                    fold_cursor_line += fold.line_offset
                    fold_cursor_offset = cursor_offset - fold.offset
                    break

            buffer.cursor_line = fold_cursor_line
            buffer.cursor_offset = fold_cursor_offset

    async def write(self, text: str, *, hide_output: bool = False) -> TerminalDamage:
        """Write to the terminal.

        Args:
            text: Text to write.
            hide_output: Hide visible output from buffers.

        Returns:
            What the write changed across the two buffers.
        """
        alternate_buffer = self.alternate_buffer
        scrollback_buffer = self.scrollback_buffer

        alternate_buffer.begin_updates()
        scrollback_buffer.begin_updates()
        # Write sequences and update
        if hide_output:
            for ansi_command in self._ansi_stream.feed(text):
                await ansi_command.apply_hidden(self)
        else:
            for ansi_command in self._ansi_stream.feed(text):
                await ansi_command.apply(self)

        return scrollback_buffer.consume_updates().paired(alternate_buffer.consume_updates())

    def get_cursor_line_offset(self, buffer: Buffer) -> int:
        """The cursor offset within the un-folded lines."""
        cursor_folded_line = buffer.folded_lines[buffer.cursor_line]
        cursor_line_offset = cursor_folded_line.line_offset
        line_no = cursor_folded_line.line_no
        line = buffer.lines[line_no]
        position = 0
        for folded_line_offset, folded_line in enumerate(line.folds):
            if folded_line_offset == cursor_line_offset:
                position += buffer.cursor_offset
                break
            position += len(folded_line.content)
        return position

    def clear_buffer(self, clear: ClearType) -> None:
        buffer = self.buffer
        if clear == "screen":
            buffer.clear(self.advance_updates())
        elif clear == "cursor_to_end":
            buffer.update_all()
            folded_cursor_line = buffer.cursor_line
            cursor_line, cursor_line_offset = buffer.cursor
            while buffer.cursor_line >= len(buffer.folded_lines):
                self.add_line(buffer, Text())
            line = buffer.lines[cursor_line]
            del buffer.lines[cursor_line + 1 :]
            del buffer.line_to_fold[cursor_line + 1 :]
            del buffer.folded_lines[folded_cursor_line + 1 :]
            self.update_line(buffer, cursor_line, line.content[:cursor_line_offset])
        else:
            buffer.clear(self.advance_updates())

    def scroll_buffer(self, direction: int, lines: int) -> None:
        """Scroll the buffer.

        Args:
            direction: +1 for down, -1 for up.
            lines: Number of lines.
        """
        buffer = self.buffer
        margin_top, margin_bottom = buffer.scroll_margin.get_line_range(self.height)

        gutter_lines = max(0, buffer.height - self.height)

        if direction == -1:
            # up (first in test)
            for line_no in range(margin_top, margin_bottom + 1):
                copy_line_no = line_no + lines
                copy_content = Text()
                copy_style = Style.null()
                if copy_line_no <= margin_bottom:
                    try:
                        copy_line = buffer.lines[copy_line_no + gutter_lines]
                    except IndexError:
                        pass
                    else:
                        copy_content = copy_line.content
                        copy_style = copy_line.style

                self.update_line(
                    buffer, line_no + gutter_lines, copy_content, copy_style
                )
        else:
            # down
            for line_no in reversed(range(margin_top, margin_bottom + 1)):
                copy_line_no = line_no - lines
                copy_content = Text()
                copy_style = Style.null()
                if copy_line_no >= margin_top:
                    try:
                        copy_line = buffer.lines[copy_line_no + gutter_lines]
                    except IndexError:
                        pass
                    else:
                        copy_content = copy_line.content
                        copy_style = copy_line.style
                self.update_line(
                    buffer, line_no + gutter_lines, copy_content, copy_style
                )

    @classmethod
    def _expand_content(cls, content: Text, offset: int, style: Style) -> Text:
        """Expand content to be at least as long as a given offset.

        Args:
            content: Text to expand.
            offset: Offset within the content.
            style: Style of padding.

        Returns:
            Styled terminal text.
        """
        if offset > len(content):
            content += Text.styled(" " * (offset - len(content)), style)
        return content

    def _line_updated(self, buffer: Buffer, line_no: int) -> None:
        """Mark a line has having been udpated.

        Args:
            buffer: Buffer to use.
            line_no: Line number to mark as updated.
        """
        try:
            buffer.lines[line_no].updates = self.advance_updates()
            buffer.update_line(line_no)
        except IndexError:
            pass

    def _fold_line(self, line_no: int, line: Text, width: int) -> list[LineFold]:
        updates = self._updates
        if not self.auto_wrap:
            return [LineFold(line_no, 0, 0, line, updates)]
        if not width:
            return [LineFold(0, 0, 0, line, updates)]
        line_length = line.cell_len
        if line_length <= width:
            return [LineFold(line_no, 0, 0, line, updates)]

        offsets = list(accumulate(len(part) for part in chop_cells(line.plain, max(2, width))))
        folded_lines = line.divide(offsets[:-1])
        offsets = [0, *accumulate(len(line) for line in folded_lines)][:-1]
        folds = [
            LineFold(line_no, line_offset, offset, folded_line, updates)
            for line_offset, (offset, folded_line) in enumerate(
                zip(offsets, folded_lines)
            )
        ]
        assert len(folds)
        return folds

    def add_line(
        self, buffer: Buffer, content: Text, style: Style = Style.null()
    ) -> None:
        updates = self.advance_updates()
        line_no = buffer.line_count
        width = self.width
        line_record = LineRecord(
            content,
            style,
            updates=updates,
        )
        line_record.folds[:] = self._fold_line(line_no, line_record.content, width)
        buffer.lines.append(line_record)
        folds = line_record.folds
        buffer.line_to_fold.append(len(buffer.folded_lines))
        fold_count = len(buffer.folded_lines)
        buffer.update_lines(range(fold_count, fold_count + len(folds)))
        buffer.folded_lines.extend(folds)
        buffer.updates = updates

    def update_line(
        self, buffer: Buffer, line_index: int, line: Text, style: Style | None = None
    ) -> None:
        """Update a line (potentially refolding and moving subsequencte lines down).

        Args:
            buffer: Buffer.
            line_index: Line index (unfolded).
            line: New line content.
            style: New background style, or `None` not to update.
        """
        while line_index >= len(buffer.lines):
            self.add_line(buffer, Text())

        line_record = buffer.lines[line_index]
        line_record.replace_content(line)
        line_expanded_tabs = line_record.content.copy()
        line_expanded_tabs.expand_tabs(8)
        buffer.max_line_width = max(
            line_expanded_tabs.cell_len, buffer.max_line_width
        )
        if style is not None:
            line_record.style = style
        line_record.folds[:] = self._fold_line(
            line_index, line_expanded_tabs, self.width
        )
        line_record.updates = self.advance_updates()

        fold_start = buffer.line_to_fold[line_index]
        buffer.update_lines(range(fold_start, fold_start + len(line_record.folds)))

        fold_line = buffer.line_to_fold[line_index]
        del buffer.line_to_fold[line_index:]
        del buffer.folded_lines[fold_line:]

        for line_no in range(line_index, buffer.line_count):
            line_record = buffer.lines[line_no]
            buffer.line_to_fold.append(len(buffer.folded_lines))
            for fold in line_record.folds:
                buffer.folded_lines.append(fold)

    def ensure_mouse_tracking(self) -> MouseTracking:
        """Return the active mouse tracking record, creating it on first use."""
        if self.mouse_tracking is None:
            self.mouse_tracking = MouseTracking()
        return self.mouse_tracking
