"""Collapse the newest long message from its end, where only its later parts are drawn."""

import asyncio
import sys

from PySide6.QtGui import QImage

from tools.qt_drive import Scenario, main


def blank(image: QImage) -> bool:
    """Whether the picture is one colour: nothing is drawn in it."""
    small = image.convertToFormat(QImage.Format.Format_RGB32)
    first = small.pixel(0, 0)
    return all(small.pixel(x, y) == first
               for y in range(0, small.height(), 3) for x in range(0, small.width(), 3))


class CollapseScenario(Scenario):
    summary = "collapse the newest long message; fail if the window ever shows nothing"

    async def run(self) -> None:
        self.app.resize(412, 915)
        await self.open_named("reader")
        window = self.page.message_history.window
        await asyncio.sleep(2)
        drawn = window.model_rows.fragments
        last = drawn[-1]
        head = last.message_head(window.toggleable_fragments())
        assert window.message_top(head.key) is None, "the message's first part must lie above what is drawn"
        assert not blank(window.viewport().grab().toImage()), "the open message draws"
        window.toggle_fragment(last.collapse_link)
        loop = asyncio.get_running_loop()
        began = loop.time()
        pictures = empty = 0
        while loop.time() - began < 3:
            pictures += 1
            empty += blank(window.viewport().grab().toImage())
            await asyncio.sleep(0)
        shown = {part.shown.collapsed for part in window.toggleable_fragments()
                 if part.source_identity == last.source_identity}
        print(f"pictures {pictures} empty {empty} collapsed {shown}", flush=True)
        assert pictures > 50, f"only {pictures} pictures taken"
        assert shown == {True}, f"the message did not collapse: {shown}"
        assert window.message_top(head.key) is not None, "the collapsed message is not drawn"
        assert not empty, f"{empty} of {pictures} pictures showed an empty window"


if __name__ == "__main__":
    main(sys.argv)
