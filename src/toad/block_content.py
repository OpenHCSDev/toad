"""Declared block capabilities shared by scene and original source consumers."""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from textual.selection import Selection

from toad.menus import KeyedMenuCommand, MenuCommand, MenuConversation
from toad.widget_actions import ExclusiveKeys


class BlockInteraction:
    """Block surfaces providing context menus, clipboard, and prompt text."""

    def get_block_menu(self) -> Iterable[MenuCommand]:
        return ()

    def get_clipboard_text(self) -> str:
        return ""

    def get_prompt_text(self) -> str:
        return self.get_clipboard_text()


class BlockContent(BlockInteraction):
    """Non-interactive blocks inherit empty content and expansion behavior."""

    def can_expand(self) -> bool:
        return False

    def is_block_expanded(self) -> bool:
        return False

    def expand_block(self) -> None:
        pass

    def collapse_block(self) -> None:
        pass


class SelectsSource(BlockContent):
    """Selecting the block extracts the same source text copying gives, not its painted rows."""

    def get_selection(self, selection: Selection) -> tuple[str, str]:
        return selection.extract(self.get_clipboard_text()), "\n"


class ExpansionCommand(ExclusiveKeys, KeyedMenuCommand, declared_name=None):
    """Collapse and expand alternate on one block, so they share their key."""

    key = "x"


@dataclass(frozen=True)
class CollapseCommand(ExpansionCommand):
    block: BlockContent
    description = "Collapse"

    def apply(self, conversation: MenuConversation) -> None:
        self.block.collapse_block()


@dataclass(frozen=True)
class ExpandCommand(ExpansionCommand):
    block: BlockContent
    description = "Expand"

    def apply(self, conversation: MenuConversation) -> None:
        self.block.expand_block()
