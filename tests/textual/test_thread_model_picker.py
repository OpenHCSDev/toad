"""A thread's model picker on Textual takes the steps Qt's does
(tests/model/test_grouped_model_picker.py): Core's catalogue grouped by CLI, each CLI filling in
as it answers, Connect a provider through the one shared owner, an option asked in the same list,
and the pick forking a thread on another provider."""

from __future__ import annotations

from pathlib import Path

from agent_comms.installer.harness_install import PiHarness

from support.model_catalogue import (
    CODEX_LISTING,
    GROUPED,
    REASONING_ROWS,
    SIGN_IN,
    RecordedSignIn,
    assert_applied,
    two_installed_clis,
)
from toad.client.model_selection import ThreadModelPick
from toad.widgets.comms_command_dialog import ThreadModelChoiceDialog
from toad.widgets.model_selection import ConnectProvider


async def test_the_textual_picker_groups_each_clis_models_and_picks_one_with_its_option(
    workspace, tmp_path: Path, monkeypatch,
) -> None:
    core = two_installed_clis(tmp_path, monkeypatch)
    state = core.answered_but_codex()
    async with workspace.app(size=(120, 40)) as ui:
        app, pilot = ui.textual
        picked: list[ThreadModelPick] = []
        dialog = ThreadModelChoiceDialog(state, "test-scope")
        app.push_screen(dialog, picked.append)
        await ui.until(lambda: dialog.selection.is_attached, why="the picker to open")
        picker = dialog.selection
        picker.picking = signing_in = RecordedSignIn()

        def rows() -> list[str]:
            options = picker.option_list
            return [options.get_option_at_index(row).prompt.plain
                    for row in range(options.option_count)]

        await ui.until(lambda: rows() == CODEX_LISTING, why="every CLI but Codex")
        picker.catalogue_changed(core.answered())
        await ui.until(lambda: rows() == GROUPED, why="Codex's models")

        assert await pilot.click(picker.query_one(ConnectProvider))
        await ui.until(lambda: rows() == SIGN_IN, why="each CLI's sign-in")
        await ui.press(*"codex", "enter")
        await ui.until(lambda: rows() == GROUPED, why="the models again")
        assert signing_in.logins == [PiHarness.provider_login("openai-codex")]

        await ui.press(*"gem b", "enter")
        await ui.until(lambda: rows() == REASONING_ROWS, why="Gem B's reasoning option")
        await ui.press("ctrl+u", *"low", "enter")
        await ui.until(lambda: bool(picked), why="the pick")
        assert_applied(core, picked[0])
