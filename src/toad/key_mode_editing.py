"""Each saved key mode as the editing engine an editor holds: native editing for `Standard`, a
real Neovim session for the modal modes. An editor builds its mode's engine
(`KeyModeEditing.of(mode)`); keys stay declared under the saved modes (`toad.key_modes`)."""
from __future__ import annotations

from textual.document._document import Selection
from textual.document._editing import EditingMode

from toad.key_modes import KeyMode, Standard, VimInsert, VimNormal, VimVisual
from toad.neovim_editing import NeovimEditing


class KeyModeEditing(EditingMode):
    """What every key mode does in an editor before an engine of its own answers."""

    @classmethod
    def of(cls, mode: type[KeyMode]) -> type[KeyModeEditing]:
        """The engine running `mode`: the one editing class declared on that saved mode."""
        engine, = (engine for engine in cls.declared_engines() if mode in engine.__bases__)
        return engine

    @classmethod
    def declared_engines(cls) -> list[type[KeyModeEditing]]:
        """Every editing class below this one, nested engines included."""
        return [engine for child in cls.__subclasses__() for engine in (child, *child.declared_engines())]

    def send_key(self, editor, key: str, character: str = "") -> bool:
        """Native standard editing lets the toolkit's own text widget consume keystrokes."""
        return False

    def dismiss_input(self, editor) -> None:
        """Escape with no popup open leaves the editor for its conversation window."""
        editor.leave_modal_editor()

    def set_text(self, editor, text: str) -> None:
        editor.set_native_text(text)

    def insert_text(self, editor, text: str) -> None:
        editor.insert_native_text(text)

    def clear_text(self, editor) -> None:
        editor.clear_native_text()

    def replace_span(self, editor, row: int, start: int, end: int, text: str) -> None:
        editor.replace_native_span(row, start, end, text)

    def move_to_end(self, editor) -> None:
        """The editor's own end of text: Textual's document end and Qt's text cursor differ,
        so each editor answers it (EditingMode's version reads a TextArea's document)."""
        editor.move_native_cursor_to_end()

    def engine_regions(self) -> tuple[Selection, ...]:
        """Visual selection regions reported by an attached modal engine (none in Standard)."""
        return ()

    def attach_surface(self, editor) -> None:
        """Attach a toolkit editor surface (native `Standard` needs no external engine)."""
        return None


class StandardEditing(Standard, KeyModeEditing, declared_name=None):
    """Ordinary native text entry and navigation, in the toolkit's own text widget."""


class NeovimKeyModeEditing(NeovimEditing, KeyModeEditing, declared_name=None):
    """A modal key mode running in a real Neovim session."""


class VimInsertEditing(VimInsert, NeovimKeyModeEditing, declared_name=None):
    """Neovim started in Insert mode."""


class VimNormalEditing(VimNormal, NeovimKeyModeEditing, declared_name=None):
    """Neovim started in Normal mode."""


class VimVisualEditing(VimVisual, NeovimKeyModeEditing, declared_name=None):
    """Neovim started in Visual mode."""
