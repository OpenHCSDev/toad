"""A thread's model picker, in Textual and in Qt, lists Core's catalogue grouped by the CLI that
lists each model, each CLI filling in as it answers; connecting a provider lists each CLI's
sign-in through the one shared owner; a model whose pick carries an option asks for it in the
same list, and the pick is Core's one model pick, which forks a thread on another provider."""

from __future__ import annotations

import asyncio
import os
import threading
from pathlib import Path

from agent_comms.comms import Comms
from agent_comms.installer.active_route import CommsRoute
from agent_comms.installer.harness_install import (
    AntigravityHarness,
    CodexHarness,
    InstalledHarness,
    PiHarness,
)
from agent_comms.installer.model_listing import CatalogChoice, CliModelId, ReasoningOption
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.setting_roles import ModelSetting
from agent_comms.registry.thread_model import DeclaredModel
from agent_comms.registry.thread_status import StoppedThreadStatus
from agent_comms.registry.threads import NativeThread
from agent_comms.transport.served_tools.served import ServedRequest
from agent_comms.transport.tool_caller import HumanCaller
from agent_comms.messaging.display_references import ProjectReferences
from PySide6.QtWidgets import QApplication, QWidget

from toad.client.model_selection import ThreadModelPick, ThreadModelSelection, ThreadModelState
from toad.markdown_links import LinkContext
from toad.preferences import DiffSettings
from toad.qt.lines import QtLineRenderer
from toad.qt.menu import QtMenu
from toad.qt.model_selection import QtThreadModelChoiceDialog
from toad.qt.theme import current_scheme
from toad.widgets.comms_command_dialog import ThreadModelChoiceDialog, ThreadModelPicker
from toad.widgets.model_selection import ConnectProvider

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
]
# Before Codex answers, every other CLI's models are there and Codex says it is listing.
CODEX_LISTING = [*GROUPED[:5], "Codex · listing its models"]
# Connect a provider: each installed CLI's sign-in.
SIGN_IN = ["Connect a provider", "  Antigravity", "  Codex", "  Pi"]
# Gem B's reasoning option: the level a pick starts on marked.
REASONING_ROWS = ["Gem B · Thinking Level", "✓ High · high", "  Low · low"]


class LocalCore:
    """Core answering in this process, as a local Toad's CoreAccess does."""

    def __init__(self, comms: Comms) -> None:
        self.comms = comms
        self.codex_answers = threading.Event()

    def call(self, request):
        return ServedRequest.serving(request).apply_without_thread(self.comms, HumanCaller())

    def read(self) -> ThreadModelState:
        return ThreadModelState.read(self, "architect")

    def answered_but_codex(self) -> ThreadModelState:
        """The catalogue once every CLI but Codex, which is still listing, has answered."""
        self.read()
        listings = self.comms.configuration_catalogs.catalog_for(ModelSetting).listings
        for (harness, _key), listing in tuple(listings.items()):
            if harness is not CodexHarness:
                listing.result(timeout=10)
        return self.read()

    def answered(self) -> ThreadModelState:
        self.codex_answers.set()
        listings = self.comms.configuration_catalogs.catalog_for(ModelSetting).listings
        for listing in tuple(listings.values()):
            listing.result(timeout=10)
        return self.read()


class RecordedSignIn:
    """The thread tab's sign-in, as the picker hands it over."""

    def __init__(self) -> None:
        self.logins: list[tuple[str, ...]] = []

    def sign_in_from(self, picker: ThreadModelSelection, cli) -> None:
        self.logins.append(cli.login)


def two_installed_clis(tmp_path: Path, monkeypatch) -> LocalCore:
    """Antigravity and Codex installed, each listing its own models through Core's catalogue,
    Codex only once the test lets it answer; the host's CLIs stay out."""
    monkeypatch.setenv("AGENT_COMMS_AGENT_MODELS", "anthropic/claude-opus-4-6")
    monkeypatch.setattr(InstalledHarness, "installed", classmethod(
        lambda cls: cls in (AntigravityHarness, CodexHarness)))
    comms = Comms(CommsRoute(tmp_path / "comms"))
    core = LocalCore(comms)

    async def codex(cls, models, worktree):
        await asyncio.to_thread(core.codex_answers.wait, 10)
        return await _listed(cls, ("sol-2", "Sol 2"), options=())

    monkeypatch.setattr(AntigravityHarness, "reported_models", classmethod(
        lambda cls, models, worktree: _listed(cls, ("gem-a", "Gem A"), ("gem-b", "Gem B"))))
    monkeypatch.setattr(CodexHarness, "reported_models", classmethod(codex))
    comms.registry.declare(
        NativeThread("architect", frozenset({"comms"}), Checkout(tmp_path),
                     model=DeclaredModel("anthropic/claude-opus-4-6")),
        StoppedThreadStatus(),
    )
    return core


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
        await ui.until(lambda: dialog.picker.is_attached, why="the picker to open")
        picker = dialog.picker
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
