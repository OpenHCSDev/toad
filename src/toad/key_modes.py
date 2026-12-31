"""Saved profiles select an editing owner, not a handwritten command subset.

A key mode is the saved choice and the class every key is declared under; it runs as the
editing engine declared for it beside the editor it drives (`toad.key_mode_editing`).
"""
from __future__ import annotations

from typing import ClassVar

from python_introspect.nominal.declared_choice import DeclaredChoice
from formbridge.key_declarations import ModalInputMode, NavigationKey, TextEntryMode


class KeyMode(TextEntryMode, DeclaredChoice, affix=""):
    """The saved preference selects native editing or a real Neovim initial state."""

    @classmethod
    def present_badge(cls, badge, shown) -> None:
        badge.show_mode_label(shown.label)
        badge.show()


class Standard(KeyMode):
    """Ordinary native text entry and navigation."""

    label = "STANDARD"

    @classmethod
    def present_badge(cls, badge, shown) -> None:
        badge.setText("")
        badge.hide()


class ModalKeyMode(KeyMode, ModalInputMode, declared_name=None):
    """Modal editing backed by a real Neovim session; keys that answer only while Neovim edits
    are declared under this class."""

    initial_keys: ClassVar[str] = ""
    map_modes: ClassVar[tuple[str, ...]] = ()

    @classmethod
    def binding_mode(cls) -> type[TextEntryMode]:
        """A modal mode's bindings are declared under the saved mode itself, whichever engine
        runs it (TextEntryMode's classmethod contract: DOMNode asks the mode class)."""
        return next(mode for mode in cls.__mro__ if mode in KeyMode.members_with(ModalKeyMode))


class VimInsert(ModalKeyMode):
    """Start Neovim in Insert mode."""

    initial_keys = "i"
    map_modes = ("i",)

    @classmethod
    def navigation_spellings(cls, key: type[NavigationKey]) -> tuple[str, ...]:
        """Insert types its letters; only a modal input mode's spelling is an arrow there."""
        return super(ModalInputMode, cls).navigation_spellings(key)


class VimNormal(ModalKeyMode):
    """Start Neovim in Normal mode."""

    map_modes = ("n", "o")


class VimVisual(ModalKeyMode):
    """Start Neovim in Visual mode."""

    initial_keys = "v"
    map_modes = ("x",)
