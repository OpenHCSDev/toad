"""Tap the composer on a phone, in a thread and in a channel: the tap opens the keyboard there."""

import asyncio
import sys

from PySide6.QtWidgets import QApplication

from toad.client import platform
from toad.client.platform import AndroidPlatform
from toad.qt.composer import ComposerEditor
from tools.qt_drive import Scenario, main


class KeyboardScenario(Scenario):
    summary = "tap the composer on Android, in a thread and a channel; the tap opens the keyboard there"
    asked: list[str] = []

    @classmethod
    def before_open(cls) -> None:
        platform.host = AndroidPlatform
        ComposerEditor._show_ime_if_hidden = staticmethod(lambda: cls.asked.append("keyboard"))

    async def run(self) -> None:
        self.app.resize(412, 915)
        for name in ("reader", "#team"):
            await self.open_named(name)
            self.asked.clear()
            editor = self.page.composer.editor
            await self.window_tap(editor, editor.rect().center())
            await asyncio.sleep(0.6)
            assert self.asked, f"a tap on the composer of {name} did not open the keyboard"
            assert QApplication.focusWidget() is editor, f"the tap put the cursor in {QApplication.focusWidget()!r}"


if __name__ == "__main__":
    main(sys.argv)
