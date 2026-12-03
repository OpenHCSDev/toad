"""A thread's model picker, in Textual and in Qt, lists Core's catalogue grouped by the CLI that
lists each model; a model whose pick carries an option asks for it in the same list, and the
pick is Core's one model pick, which forks a thread on another provider."""

from __future__ import annotations

from pathlib import Path

from agent_comms.comms import Comms
from agent_comms.installer.active_route import CommsRoute
from agent_comms.installer.harness_install import AntigravityHarness, CodexHarness, InstalledHarness
from agent_comms.installer.model_listing import CatalogChoice, CliModelId, ReasoningOption
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_model import DeclaredModel
from agent_comms.registry.thread_status import StoppedThreadStatus
from agent_comms.registry.threads import NativeThread
from agent_comms.transport.served_tools.served import ServedRequest
from agent_comms.transport.tool_caller import HumanCaller
from PySide6.QtWidgets import QApplication, QWidget

from toad.client.model_selection import ThreadModelPick, ThreadModelState
from toad.qt.model_selection import QtThreadModelChoiceDialog
from toad.widgets.comms_command_dialog import ThreadModelChoiceDialog, ThreadModelPicker

REASONING = (ReasoningOption(choices=(CatalogChoice("Low", "low"), CatalogChoice("High", "high")),
                             default="high"),)

# Each frontend's rows: a CLI's heading above its models, the thread's model marked, a pick on
# another provider's model badged as forking.
GROUPED = [
    "Pi",
    "✓ anthropic/claude-opus-4-6",
    "Antigravity",
    "  Gem A · antigravity/gem-a · ↪ forks",
    "  Gem B · antigravity/gem-b · ↪ forks",
    "Codex",
    "  Sol 2 · openai-codex/sol-2 · ↪ forks",
    "CLI inbox",
    "  CLI inbox · cli-inbox",
]
# Gem B's reasoning option: the level a pick starts on marked.
REASONING_ROWS = ["Gem B · Thinking Level", "✓ High · high", "  Low · low"]


class LocalCore:
    """Core answering in this process, as a local Toad's CoreAccess does."""

    def __init__(self, comms: Comms) -> None:
        self.comms = comms

    def call(self, request):
        return ServedRequest.serving(request).apply_without_thread(self.comms, HumanCaller())


def two_installed_clis(tmp_path: Path, monkeypatch) -> LocalCore:
    """Antigravity and Codex installed, each listing its own models through Core's catalogue;
    the host's CLIs stay out."""
    monkeypatch.setenv("AGENT_COMMS_AGENT_MODELS", "anthropic/claude-opus-4-6")
    monkeypatch.setattr(InstalledHarness, "installed", classmethod(
        lambda cls: cls in (AntigravityHarness, CodexHarness)))
    monkeypatch.setattr(AntigravityHarness, "reported_models", classmethod(
        lambda cls, models, worktree: _listed(cls, ("gem-a", "Gem A"), ("gem-b", "Gem B"))))
    monkeypatch.setattr(CodexHarness, "reported_models", classmethod(
        lambda cls, models, worktree: _listed(cls, ("sol-2", "Sol 2"), options=())))
    comms = Comms(CommsRoute(tmp_path / "comms"))
    comms.registry.declare(
        NativeThread("architect", frozenset({"comms"}), Checkout(tmp_path),
                     model=DeclaredModel("anthropic/claude-opus-4-6")),
        StoppedThreadStatus(),
    )
    return LocalCore(comms)


async def _listed(harness, *models: tuple[str, str], options=REASONING):
    return tuple(harness.catalog_model(CliModelId(model), name, "", options) for model, name in models)


def assert_applied(core: LocalCore, pick: ThreadModelPick) -> None:
    """The pick is Core's model pick: Gem B is another provider, so the thread forks onto it at
    the chosen level, and the original keeps its model."""
    changed = core.call(pick.request("architect"))
    assert changed.forked_from == "architect"
    child = core.comms.registry.require(changed.thread)
    assert child.model == DeclaredModel("antigravity/gem-b")
    assert child.thinking_level.declared_name == "low"
    assert core.comms.registry.require("architect").model == DeclaredModel("anthropic/claude-opus-4-6")


def test_the_qt_picker_groups_each_clis_models_and_picks_one_with_its_option(
    tmp_path: Path, monkeypatch,
) -> None:
    core = two_installed_clis(tmp_path, monkeypatch)
    QApplication.instance() or QApplication([])
    host = QWidget()
    dialog = QtThreadModelChoiceDialog(ThreadModelState.read(core, "architect"), "test-scope", host)
    selection = dialog.selection

    def rows() -> list[str]:
        return [selection.option_list.item(row).text() for row in range(selection.option_list.count())]

    dialog.open_picker()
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


async def test_the_textual_picker_groups_each_clis_models_and_picks_one_with_its_option(
    workspace, tmp_path: Path, monkeypatch,
) -> None:
    core = two_installed_clis(tmp_path, monkeypatch)
    state = ThreadModelState.read(core, "architect")
    async with workspace.app(size=(120, 40)) as ui:
        app, _pilot = ui.textual
        picked: list[ThreadModelPick] = []
        app.push_screen(ThreadModelChoiceDialog(state, "test-scope"), picked.append)
        await ui.until(lambda: bool(app.screen.query(ThreadModelPicker)), why="the picker to open")
        picker = app.screen.query_one(ThreadModelPicker)

        def rows() -> list[str]:
            options = picker.option_list
            return [options.get_option_at_index(row).prompt.plain
                    for row in range(options.option_count)]

        await ui.step()
        assert rows() == GROUPED
        await ui.press(*"gem b", "enter")
        await ui.until(lambda: rows() == REASONING_ROWS, why="Gem B's reasoning option")
        await ui.press("ctrl+u", *"low", "enter")
        await ui.until(lambda: bool(picked), why="the pick")
        assert_applied(core, picked[0])
