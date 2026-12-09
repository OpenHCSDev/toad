"""The TUI's tab keys in the Qt client: K/J select, H/L go through visited tabs, Ctrl+Shift+K/J
move the tab; in a text field the same letters are typed."""

import asyncio
import sys

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from toad.key_modes import VimInsert, VimNormal
from toad.settings_schema import SETTINGS

from tools.qt_drive import Scenario, main, until


class TabKeysScenario(Scenario):
    summary = "the TUI's tab keys select, revisit and move tabs in Qt; a text field types them"

    async def press(self, key, modifiers=Qt.KeyboardModifier.NoModifier) -> None:
        """A key pressed while reading, not writing: on the desktop a switched-to tab focuses
        its composer, where the same letter is typed (the end of the walk checks that)."""
        self.app.clear_focus()
        await asyncio.sleep(0.2)
        QTest.keyClick(self.app, key, modifiers)
        await asyncio.sleep(0.5)
        order = self.app.tab_order

    def selected(self) -> str:
        return self.tabs()[self.app.tabs.currentIndex()]

    async def run(self) -> None:
        self.app.resize(1000, 800)
        self.app.saved_settings.set(SETTINGS.ui.key_mode, VimInsert)
        for name in ("reader", "#team", "other"):
            await self.open_named(name)
        tabs = self.tabs()
        assert len(tabs) == 3, tabs
        self.app.clear_focus()
        await asyncio.sleep(0.3)
        start = self.app.tabs.currentIndex()
        await self.press(Qt.Key.Key_K, Qt.KeyboardModifier.ShiftModifier)
        assert self.app.tabs.currentIndex() == (start + 1) % 3, f"K selected {self.selected()!r}, not the next tab"
        await self.press(Qt.Key.Key_J, Qt.KeyboardModifier.ShiftModifier)
        assert self.app.tabs.currentIndex() == start, f"J selected {self.selected()!r}, not the previous tab"
        visited = self.selected()
        await self.press(Qt.Key.Key_J, Qt.KeyboardModifier.ShiftModifier)
        await self.press(Qt.Key.Key_H, Qt.KeyboardModifier.ShiftModifier)
        assert self.selected() == visited, f"H went to {self.selected()!r}, not the tab visited before"
        await self.press(Qt.Key.Key_L, Qt.KeyboardModifier.ShiftModifier)
        assert self.selected() != visited, "L did not go forward again"
        moved, index = self.selected(), self.app.tabs.currentIndex()
        if index == 2:
            await self.press(Qt.Key.Key_J, Qt.KeyboardModifier.ShiftModifier)
            moved, index = self.selected(), self.app.tabs.currentIndex()
        await self.press(Qt.Key.Key_K, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier)
        await until(lambda: self.tabs().index(moved) == index + 1, f"Ctrl+Shift+K to move {moved!r} right")
        assert self.selected() == moved, "moving the tab selected another"
        # In the composer's Normal mode the tab keys are the workspace's, as in the TUI.
        self.app.saved_settings.set(SETTINGS.ui.key_mode, VimNormal)
        editor = self.page.composer.editor
        await self.window_tap(editor, editor.rect().center())
        await until(lambda: editor.allows_application_commands, "the composer's Neovim in Normal mode")
        before = self.app.tabs.currentIndex()
        QTest.keyClick(editor, Qt.Key.Key_K, Qt.KeyboardModifier.ShiftModifier)
        await asyncio.sleep(0.6)
        assert self.app.tabs.currentIndex() == (before + 1) % 3, "K in the composer's Normal mode did not select the next tab"
        self.app.saved_settings.set(SETTINGS.ui.key_mode, VimInsert)
        editor = self.page.composer.editor
        await self.window_tap(editor, editor.rect().center())
        await asyncio.sleep(0.6)
        before = self.app.tabs.currentIndex()
        QTest.keyClicks(editor, "JKHL")
        await asyncio.sleep(0.5)
        assert self.app.tabs.currentIndex() == before, "a letter typed in the composer switched tabs"
        assert "JKHL" in editor.toPlainText(), f"the composer holds {editor.toPlainText()!r}"


if __name__ == "__main__":
    main(sys.argv)
