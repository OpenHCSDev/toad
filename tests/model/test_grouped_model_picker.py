"""A thread's model picker on Qt lists Core's catalogue grouped by the CLI that lists each model,
each CLI filling in as it answers; Connect a provider lists each CLI's sign-in through the one
shared owner; a model whose pick carries an option asks for it in the same list, and the pick is
Core's one model pick, which forks a thread on another provider. Textual's picker takes the same
steps (tests/textual/test_thread_model_picker.py)."""

from __future__ import annotations

import os
from pathlib import Path

from agent_comms.installer.harness_install import PiHarness
from agent_comms.messaging.display_references import ProjectReferences
from PySide6.QtWidgets import QApplication, QWidget

from support.model_catalogue import (
    CODEX_LISTING,
    GROUPED,
    REASONING_ROWS,
    SIGN_IN,
    RecordedSignIn,
    assert_applied,
    two_installed_clis,
)
from toad.markdown_links import LinkContext
from toad.patch import DiffSettings
from toad.qt.lines import QtLineRenderer
from toad.qt.menu import QtMenu
from toad.qt.model_selection import QtThreadModelChoiceDialog
from toad.qt.theme import current_scheme


def test_the_qt_picker_groups_each_clis_models_and_picks_one_with_its_option(
    tmp_path: Path, monkeypatch,
) -> None:
    core = two_installed_clis(tmp_path, monkeypatch)
    QApplication.instance() or QApplication([])
    host = QWidget()
    # The window it opens over has the window's own menu, as QtToadApp has.
    QtMenu(host, QtLineRenderer(current_scheme(os.environ), LinkContext(tmp_path, ProjectReferences()),
                                DiffSettings()))
    dialog = QtThreadModelChoiceDialog(core.answered_but_codex(), "test-scope", host)
    selection = dialog.selection
    selection.picking = signing_in = RecordedSignIn()

    def rows() -> list[str]:
        return [selection.option_list.item(row).text() for row in range(selection.option_list.count())]

    dialog.open_picker()
    assert rows() == CODEX_LISTING
    selection.catalogue_changed(core.answered())
    assert rows() == GROUPED

    selection.connect_button.click()
    assert rows() == SIGN_IN
    selection.search_input.setText("codex")
    selection.submit()
    assert signing_in.logins == [PiHarness.provider_login("openai-codex")]
    assert rows() == GROUPED

    selection.search_input.setText("gem b")
    selection.submit()
    assert rows() == REASONING_ROWS
    selection.search_input.setText("low")
    selection.submit()
    assert dialog.picked is not None
    assert_applied(core, dialog.picked)
    dialog.close()
    host.close()


async def test_apply_thread_model_choice_passes_worker_group(monkeypatch) -> None:
    """Qt's AsyncioPublications.run_worker requires keyword-only ``group=``; recording model
    usage after switching models must supply it instead of crashing with TypeError."""
    from types import SimpleNamespace
    from agent_comms.execution.pi_vocabulary import NoThinkingOverride, ServiceTier
    from agent_comms.installer.model_listing import CatalogChoice
    from agent_comms.registry.thread_model import DeclaredModel
    from agent_comms.transport.tools.model_tools import ModelChanged
    from toad.client.model_selection import ThreadModelPick, ThreadModelPicking

    recorded: list[tuple[str, str]] = []
    worker_groups: list[str] = []

    class FakeDB:
        async def record_model_usage(self, scope: str, model: str, *, last_used: int) -> None:
            del last_used
            recorded.append((scope, model))

    class FakePicking(ThreadModelPicking):
        model_history_scope = "thread-scope"

        def __init__(self) -> None:
            self.flashed: list[str] = []
            self.thread_identity = SimpleNamespace(thread_name=lambda: "pm-trainer-c")
            self.app = SimpleNamespace(
                preparation=SimpleNamespace(run_thread=self._run_thread),
                coordination_access=SimpleNamespace(
                    open_current=lambda: SimpleNamespace(
                        core=SimpleNamespace(
                            call=lambda req: ModelChanged(
                                thread="pm-trainer-c",
                                model=DeclaredModel("antigravity/gemini-4-neon"),
                                thinking_level=NoThinkingOverride,
                                service_tier=ServiceTier.STANDARD,
                            )
                        )
                    )
                ),
            )

        @staticmethod
        async def _run_thread(fn):
            return fn()

        def run_worker(self, work, *, group: str, exclusive: bool = False):
            del exclusive
            worker_groups.append(group)
            self.scheduled.append(work)
            return None

        def flash_success(self, message: str) -> None:
            self.flashed.append(message)

        def flash_error(self, message: str) -> None:
            self.flashed.append(message)

        async def run_sign_in(self, command: tuple[str, ...]) -> int:
            del command
            return 0

        def present_model_picker(self, state):
            del state
            return None

        def command_target_context(self):
            return None

        def open_model_picker(self) -> None:
            return None

        async def read_command_catalog(self):
            return ()

        def update_slash_commands(self, commands) -> None:
            del commands

    monkeypatch.setattr("toad.client.model_selection.DB", lambda: FakeDB())
    picking = FakePicking()
    picking.scheduled = []
    pick = ThreadModelPick(
        CatalogChoice(name="Gemini 4 Neon", value="antigravity/gemini-4-neon"),
    )
    result = await picking.apply_thread_model_choice(pick)
    assert result.model == DeclaredModel("antigravity/gemini-4-neon")
    assert worker_groups == ["model-history"]
    assert picking.flashed == [f"Model {DeclaredModel('antigravity/gemini-4-neon')}"]
    for work in picking.scheduled:
        await work()
    assert recorded == [("thread-scope", "antigravity/gemini-4-neon")]


def test_model_picker_ranks_current_provider_first_deduplicates_id_and_shows_loading() -> None:
    from types import SimpleNamespace
    from agent_comms.installer.model_listing import CatalogChoice, CliModels, ListedModels, ListingModels
    from toad.client.model_picker_core import RankedModel
    from toad.client.model_selection import ThreadModelSelection, ThreadModelState

    dedup = CatalogChoice(
        name="AionLabs: Aion 3.5 (openrouter/aion-labs/aion-3.5)",
        value="openrouter/aion-labs/aion-3.5",
    )
    assert RankedModel(dedup, is_current=False, is_recent=False, will_fork=True).plain_label == (
        "  AionLabs: Aion 3.5 (openrouter/aion-labs/aion-3.5) · ↪ forks"
    )
    plain = CatalogChoice(name="Gem B", value="antigravity/gem-b")
    assert RankedModel(plain, is_current=True, is_recent=False, will_fork=False).plain_label == (
        "✓ Gem B · antigravity/gem-b"
    )

    pi = CliModels(name="Pi", login=("pi",), listing=ListedModels(models=(dedup,)))
    agy = CliModels(
        name="Antigravity",
        login=("agy",),
        listing=ListedModels(models=(
            CatalogChoice(name="Gemini 3", value="antigravity/gemini-3"),
            CatalogChoice(name="Gemini 4 Neon", value="antigravity/gemini-4-neon"),
        )),
    )
    from agent_comms.registry.thread_model import DeclaredModel
    cfg = SimpleNamespace(
        model="antigravity/gemini-4-neon",
        declared_model=DeclaredModel("antigravity/gemini-4-neon"),
    )

    class DummyPicker(ThreadModelSelection):
        selection_active = True
        def search_query(self): return ""
        def restart_search(self): pass
        def highlighted_model_id(self): return None
        def present_filtered_models(self, rows, highlighted_index, summary): pass
        def choose_pick(self, pick): pass

    picker = DummyPicker()
    picker.init_model_selection()
    picker.model_state = ThreadModelState(instances=(pi, agy), configuration=cfg)
    ranked, summary = picker.rank_models("")
    rows = picker.rows(ranked)
    assert summary.endswith("current first"), summary
    assert ranked[0].choice.value == "antigravity/gemini-4-neon"
    assert rows[0].text == "Antigravity"
    assert rows[1].entry.is_current

    picker.model_state = ThreadModelState(
        instances=(CliModels(name="Pi", login=("pi",), listing=ListingModels()),),
        configuration=cfg,
    )
    _, pending_summary = picker.rank_models("")
    assert pending_summary == "Loading models…", pending_summary
