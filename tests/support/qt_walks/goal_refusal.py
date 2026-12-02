"""Save a thread's goal edit that its owner refuses: the editor stays open with the draft and
says why; the retry it then accepts closes it."""

import sys

from agent_comms.errors import GoalRefused
from agent_comms.planning.goals import Goal
from PySide6.QtWidgets import QDialogButtonBox

from tools.qt_drive import Scenario, main, until


class GoalRefusalScenario(Scenario):
    summary = "save a refused goal edit; fail unless the editor keeps the draft open, then closes on the retry"

    async def run(self) -> None:
        self.app.resize(412, 915)
        await self.open_named("goal-owner")
        bar = self.page.goal_bar
        saves: list[str] = []

        async def save(text: str) -> None:
            saves.append(text)
            if len(saves) == 1:
                raise GoalRefused("Goal changed; reopen its editor.")

        dialog = await bar.session.edit_view(Goal(text="Coordinate", id="stable-goal", published_seq=1), save)
        bar.session.present(dialog)
        dialog.editor.editor.setPlainText("Ask @peer ")
        save_button = dialog.findChild(QDialogButtonBox).button(QDialogButtonBox.StandardButton.Save)
        save_button.click()
        await until(lambda: "Goal changed" in dialog.error.text(), "the refusal shown in the editor")
        self.report("refused", visible=dialog.isVisible(), text=dialog.editor.text, saves=saves)
        assert dialog.isVisible(), "a refused edit closed its editor"
        assert dialog.editor.text == "Ask @peer ", f"a refused edit lost the draft: {dialog.editor.text!r}"
        save_button.click()
        await until(lambda: not dialog.isVisible(), "the editor closed after the retry was accepted")
        assert saves == ["Ask @peer"] * 2, saves
        self.report("accepted", saves=saves)


if __name__ == "__main__":
    main(sys.argv)
