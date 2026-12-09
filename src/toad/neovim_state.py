from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import ClassVar, Self

import msgpack
from agent_comms.nominal.declared_family import DeclaredFamily, UnknownFamilyMember
from agent_comms.nominal.field_codec import FieldCodec, boundary_decoder
from textual.cursor_shape import CursorShape, SteadyBlock, TextEntryCursor
from textual.document._document import (
    DocumentBase,
    Location,
    RangedEditResult,
    Selection,
)
from textual.document._editing import EditingFailure


class NeovimKey(DeclaredFamily, affix="Key"):
    """Only vocabulary differences are declared; native Neovim key names pass through."""

    notation: ClassVar[str]

    @classmethod
    def spelling(cls, name: str) -> str:
        try:
            return cls.member_named(name).notation
        except UnknownFamilyMember:
            return name


class EnterKey(NeovimKey):
    notation = "CR"


class EscapeKey(NeovimKey):
    notation = "Esc"


class BackspaceKey(NeovimKey):
    notation = "BS"


class DeleteKey(NeovimKey):
    notation = "Del"


class CtrlKey(NeovimKey):
    notation = "C"


class ShiftKey(NeovimKey):
    notation = "S"


class AltKey(NeovimKey):
    notation = "A"


class MetaKey(NeovimKey):
    notation = "M"


class SuperKey(NeovimKey):
    notation = "D"


class NeovimWireFailure(EditingFailure):
    """A child, transport or external Neovim protocol failure, not a Vim prefix."""


@dataclass(frozen=True)
class NeovimApiType:
    id: int
    prefix: str


@dataclass(frozen=True)
class NeovimApiMetadata:
    types: dict[str, NeovimApiType]

    @classmethod
    @boundary_decoder
    def from_response(cls, metadata: object) -> Self:
        if not isinstance(metadata, dict):
            raise NeovimWireFailure("Invalid Neovim API metadata")
        # Decode the declared field through its existing binding. Unused native
        # metadata stays opaque; no second record decoder or copied field key.
        binding, = FieldCodec.argument_fields(cls)
        return FieldCodec.construct(cls, binding.decoded_bound(metadata, {}))


@dataclass(frozen=True)
class NeovimApiInfo:
    channel: int
    metadata: NeovimApiMetadata

    @classmethod
    @boundary_decoder
    def from_response(cls, response: object) -> Self:
        if not isinstance(response, list) or len(response) != 2:
            raise NeovimWireFailure("Invalid Neovim API information response")
        channel, metadata = response
        return cls(FieldCodec.decode(int, channel), NeovimApiMetadata.from_response(metadata))


@dataclass(frozen=True)
class NeovimHandle(DeclaredFamily, affix="Handle"):
    """Native extension identity; its code belongs to this child's API metadata."""

    value: int

    @classmethod
    def api_name(cls) -> str:
        return cls.declared_name.capitalize()

    def extension(self, types: Mapping[str, NeovimApiType]) -> msgpack.ExtType:
        return msgpack.ExtType(types[self.api_name()].id, msgpack.packb(self.value))


class BufferHandle(NeovimHandle):
    pass


class WindowHandle(NeovimHandle):
    pass


class TabpageHandle(NeovimHandle):
    pass


@dataclass(frozen=True)
class NeovimMode:
    """The actual nvim_get_mode answer, decoded once inside a display update."""

    mode: str
    blocking: bool


@dataclass(frozen=True)
class NeovimRegion:
    start: Location
    end: Location

    def selection(self) -> Selection:
        return Selection(self.start, self.end)


@dataclass(frozen=True)
class NeovimDisplay:
    mode: NeovimMode
    cursor: Location
    command_line: str
    regions: tuple[NeovimRegion, ...]
    selected: str
    completed: int

    def state(self) -> NeovimState:
        member = NeovimState.for_mode(self.mode.mode)
        return member(self.mode.blocking, self.cursor, self.command_line,
                      tuple(region.selection() for region in self.regions), self.selected)


@dataclass(frozen=True)
class NeovimState(DeclaredFamily, affix="State"):
    """Behaviour derives from a mode declaration, never from the last input key."""

    blocking: bool = True
    cursor: Location = (0, 0)
    command_line: str = ""
    regions: tuple[Selection, ...] = ()
    region_text: str = ""
    mode_codes: ClassVar[tuple[str, ...]] = ()
    mode_prefixes: ClassVar[tuple[str, ...]] = ()
    mode_name: ClassVar[str] = "NEOVIM"
    cursor_shape: ClassVar[CursorShape] = SteadyBlock()

    @classmethod
    def recognizes(cls, code: str) -> bool:
        return code in cls.mode_codes or any(code.startswith(prefix) for prefix in cls.mode_prefixes)

    @classmethod
    def for_mode(cls, code: str) -> type[NeovimState]:
        """The member a Vim mode code names (``i``, ``n``, ``no``, …); the family itself
        for a code no member declares."""
        return next((member for member in NeovimState.members_with(NeovimState)
                     if member.recognizes(code)), NeovimState)

    @property
    def label(self) -> str:
        return self.mode_name + (" (PENDING)" if self.blocking else "")

    @property
    def accepts_text(self) -> bool:
        return False

    @property
    def allows_application_commands(self) -> bool:
        return False

    @property
    def allows_history_navigation(self) -> bool:
        return False

    @property
    def transferable(self) -> bool:
        return False

    def update(self, display: NeovimDisplay) -> NeovimState:
        return display.state()

    def completion(self, completion: NeovimCompletion) -> NeovimCompletion:
        return completion

    def fail(self, error: EditingFailure) -> NeovimState:
        return FailedState(cursor=self.cursor, command_line=self.command_line,
                           regions=self.regions, region_text=self.region_text, error=error)

    @property
    def binding_answers(self) -> tuple[bool, bool, bool]:
        return self.accepts_text, self.allows_application_commands, self.allows_history_navigation

    def raise_failure(self) -> None:
        pass

    def close_error(self) -> EditingFailure:
        return EditingFailure("Neovim editor closed; input was not replayed")

    def selection(self) -> Selection:
        return Selection.cursor(self.cursor)

    def selection_for_line(self, row: int) -> Selection:
        return self.selection()

    def selected_text(self) -> str:
        return ""


class TransferableState(NeovimState, declared_name=None):
    @property
    def transferable(self) -> bool:
        return not self.blocking


class TextEntryState(TransferableState, declared_name=None):
    cursor_shape = TextEntryCursor()

    @property
    def accepts_text(self) -> bool:
        return not self.blocking


class HistoryState(NeovimState, declared_name=None):
    @property
    def allows_history_navigation(self) -> bool:
        return not self.blocking


class ApplicationCommandState(TransferableState, declared_name=None):
    @property
    def allows_application_commands(self) -> bool:
        return not self.blocking


class StartingState(NeovimState):
    mode_name = "NEOVIM STARTING"

    def snapshot(self) -> NeovimSnapshot:
        return NeovimSnapshot(self, NotCompleted())

    @property
    def label(self) -> str:
        return self.mode_name


@dataclass(frozen=True)
class FailedState(NeovimState):
    error: EditingFailure = field(kw_only=True)

    def update(self, display: NeovimDisplay) -> NeovimState:
        return self

    def completion(self, completion: NeovimCompletion) -> NeovimCompletion:
        return NotCompleted()

    def fail(self, error: EditingFailure) -> NeovimState:
        return self

    @property
    def label(self) -> str:
        return f"NEOVIM FAILED — {self.error} — draft preserved"

    def raise_failure(self) -> None:
        raise self.error

    def close_error(self) -> EditingFailure:
        return self.error


class InsertState(TextEntryState, HistoryState):
    mode_prefixes = ("i",)
    mode_name = "INSERT"


class NormalState(ApplicationCommandState, HistoryState):
    mode_codes = ("n",)
    mode_name = "NORMAL"


class ReplaceState(TextEntryState):
    mode_prefixes = ("R",)
    mode_name = "REPLACE"


class OperatorState(NeovimState):
    mode_prefixes = ("no",)
    mode_name = "OPERATOR"


class CommandLineState(NeovimState):
    mode_codes = ("c",)
    mode_name = "COMMAND"


class VisualState(TransferableState):
    mode_codes = ("v", "s")
    mode_name = "VISUAL"

    def selection(self) -> Selection:
        if not self.regions:
            return super().selection()
        return Selection(self.regions[0].start, self.regions[-1].end)

    def selection_for_line(self, row: int) -> Selection:
        return next((region for region in self.regions if region.start[0] == row),
                    Selection.cursor(self.cursor))

    def selected_text(self) -> str:
        return self.region_text


class LineVisualState(VisualState):
    mode_codes = ("V", "S")
    mode_name = "VISUAL LINE"


class BlockVisualState(VisualState):
    mode_codes = ("\x16", "\x13")
    mode_name = "VISUAL BLOCK"


class HoldsBuffer(ABC):
    """Whose buffer a request acts on. A key typed before the buffer is open is queued, so the
    request reads the number when it is sent, not when it is made."""

    @property
    @abstractmethod
    def buffer(self) -> int: ...


class NeovimChange(ABC):
    @abstractmethod
    def apply(self, document: DocumentBase) -> RangedEditResult: ...


@dataclass(frozen=True)
class NeovimLineChange(NeovimChange):
    first: int
    last: int
    lines: tuple[str, ...]

    def apply(self, document: DocumentBase) -> RangedEditResult:
        return document.replace_lines(self.first, self.last, self.lines)


@dataclass(frozen=True)
class NeovimBufferTransfer(NeovimChange):
    lines: tuple[str, ...]

    def apply(self, document: DocumentBase) -> RangedEditResult:
        return document.replace_lines(0, document.line_count, self.lines)


class NeovimCompletion(ABC):
    @classmethod
    @boundary_decoder
    def from_native(cls, generation: int) -> NeovimCompletion:
        if generation == -1:
            return NotCompleted()
        if generation < 0:
            raise NeovimWireFailure("Invalid Neovim completed generation")
        return CompletedGeneration(generation)

    @abstractmethod
    def matches(self, generation: int) -> bool: ...


@dataclass(frozen=True)
class NotCompleted(NeovimCompletion):
    def matches(self, generation: int) -> bool:
        return False


@dataclass(frozen=True)
class CompletedGeneration(NeovimCompletion):
    generation: int

    def matches(self, generation: int) -> bool:
        return self.generation == generation


@dataclass(frozen=True)
class NeovimSnapshot:
    state: NeovimState
    completed: NeovimCompletion

    def with_lines(self) -> NeovimSnapshot:
        return NeovimSnapshot(self.state, self.completed)

    def with_display(self, display: NeovimDisplay) -> NeovimSnapshot:
        state = self.state.update(display)
        return NeovimSnapshot(state, state.completion(NeovimCompletion.from_native(display.completed)))

    def with_boundary(self, display: NeovimDisplay) -> NeovimSnapshot:
        # A mapping's in-command display is not a SafeState certificate.
        return NeovimSnapshot(self.state.update(display), NotCompleted())

    def with_failure(self, error: EditingFailure) -> NeovimSnapshot:
        return NeovimSnapshot(self.state.fail(error), NotCompleted())

    def unpainted(self) -> UnpaintedSnapshot:
        return UnpaintedSnapshot(self.state, self.completed)

    def matches[Answer](self, current: NeovimState,
                        answer: Callable[[NeovimState], Answer]) -> bool:
        return answer(self.state) == answer(current)


class UnpaintedSnapshot(NeovimSnapshot):
    """A new view has presented none of the retained owner's answers yet."""

    def matches[Answer](self, current: NeovimState,
                        answer: Callable[[NeovimState], Answer]) -> bool:
        return False


class NeovimMethod:
    method: ClassVar[str]

    @classmethod
    def selection_key(cls) -> str:
        return cls.method


class BufferLease(ABC):
    """The buffer a session holds in an engine, and what closing the session owes it."""

    @property
    @abstractmethod
    def number(self) -> int: ...

    @abstractmethod
    async def release(self) -> None: ...


class NoBuffer(BufferLease):
    """None opened yet, or the engine that held it died and took it along: nothing to delete."""

    @property
    def number(self) -> int:
        raise NeovimWireFailure("This Neovim session has no open buffer")

    async def release(self) -> None:
        pass


NO_BUFFER = NoBuffer()
