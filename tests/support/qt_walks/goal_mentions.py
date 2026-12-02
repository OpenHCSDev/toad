"""Open a thread's goal editor and type an @: it offers the sidebar's threads from when it
opens, and a thread declared while it is open."""

import asyncio
import os
import sys
from pathlib import Path

from agent_comms.comms import Comms
from agent_comms.installer.active_route import resolve_comms_route
from agent_comms.planning.goals import Goal
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.threads import NativeThread
from PySide6.QtGui import QTextCursor

from tools.qt_drive import PROJECT, Scenario, main, until


def declare(name: str) -> None:
    """Another party declares a thread on the bus this client reads."""
    comms = Comms(resolve_comms_route(Path(os.environ["COMMS_ROOT"])))
    comms.registry.declare(NativeThread(name, frozenset({"team"}), Checkout(PROJECT)))


class GoalMentionsScenario(Scenario):
    summary = "type @ in a thread's goal editor; fail unless it offers the sidebar's threads, a late one too"

    async def run(self) -> None:
        self.app.resize(412, 915)
        await self.open_named("goal-owner")
        bar = self.page.goal_bar

        async def save(text: str) -> None:
            """Never reached: this walk only types."""

        dialog = await bar.session.edit_view(Goal(text="Coordinate", id="stable-goal", published_seq=1), save)
        bar.session.present(dialog)
        draft = dialog.editor

        async def typed(text: str) -> None:
            draft.editor.setFocus()
            draft.editor.setPlainText(text)
            draft.editor.moveCursor(QTextCursor.MoveOperation.End)
            await asyncio.sleep(0)

        def offered() -> list[str]:
            return [offer.candidate.name for offer in draft.offers.offers] if draft.offers.isVisible() else []

        await typed("Ask @pe")
        await until(lambda: "peer" in offered(), "the sidebar's threads offered once the editor opens")
        self.report("opened", offered=offered(), text=draft.text)
        draft.offers.accept_current()
        assert draft.text == "Ask @peer ", draft.text
        await asyncio.get_running_loop().run_in_executor(None, declare, "latecomer")
        await typed("Ask @peer and @late")
        await until(lambda: "latecomer" in offered(), "a thread declared while the editor is open")
        self.report("declared", offered=offered(), text=draft.text)
        dialog.reject()


if __name__ == "__main__":
    main(sys.argv)
