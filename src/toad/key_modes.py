"""Saved profiles select an editing owner, not a handwritten command subset.

A key mode is the saved choice and the class every key is declared under; it runs as the
editing engine declared for it beside the editor it drives (`toad.key_mode_editing`).
"""
from __future__ import annotations

from typing import ClassVar, Self

from agent_comms.nominal.declared_choice import DeclaredChoice
from formbridge.key_declarations import ModalInputMode, NavigationKey, TextEntryMode


class KeyModeEngine:
    """An editing engine running one key mode: the subclass of that mode an editor holds."""


class KeyMode(TextEntryMode, DeclaredChoice, affix=""):
    """The saved preference selects native editing or a real Neovim initial state."""

    shows_badge: ClassVar[bool] = True

    @classmethod
    def engine(cls) -> type[Self]:
        """The editing engine this mode runs as: its one subclass that is an engine."""
        engine, = (subclass for subclass in cls.__subclasses__() if issubclass(subclass, KeyModeEngine))
        return engine


class Standard(KeyMode):
    """Ordinary native text entry and navigation."""

    label = "STANDARD"
    shows_badge = False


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
