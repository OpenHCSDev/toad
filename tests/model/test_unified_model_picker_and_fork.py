"""The thread model picker every frontend opens: Core's catalog, its current pick, its fork rule."""

from __future__ import annotations

import asyncio
from pathlib import Path

from agent_comms.comms import Comms
from agent_comms.installer.active_route import CommsRoute
from agent_comms.installer.harness_install import InstalledHarness
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.setting_roles import ModelSetting
from agent_comms.registry.thread_model import DeclaredModel
from agent_comms.registry.thread_status import NoBridgeThreadStatus, StoppedThreadStatus
from agent_comms.registry.threads import ExternalThread, NativeThread
from agent_comms.transport.served_tools.served import ServedRequest
from agent_comms.transport.tool_caller import HumanCaller
from PySide6.QtWidgets import QApplication, QWidget

from toad.client.model_selection import ThreadModelState
from toad.qt.model_selection import QtThreadModelChoiceDialog


class LocalCore:
    """Core answering in this process, as a local Toad's CoreAccess does."""

    def __init__(self, comms: Comms) -> None:
        self.comms = comms

    def call(self, request):
        return ServedRequest.serving(request).apply_without_thread(self.comms, HumanCaller())


def picker_labels(state: ThreadModelState) -> list[str]:
    QApplication.instance() or QApplication([])
    host = QWidget()
    dialog = QtThreadModelChoiceDialog(state, "test-scope", host)
    dialog.selection.open_selection()
    labels = [dialog.selection.option_list.item(i).text()
              for i in range(dialog.selection.option_list.count())]
    dialog.close()
    host.close()
    return labels


def test_a_threads_picker_lists_cores_catalog_marks_its_pick_and_badges_a_fork(
    tmp_path: Path, monkeypatch,
) -> None:
    """A native thread's picker marks its declared model and badges the pick Core would fork
    (another provider); a CLI inbox thread's picker marks CLI inbox and badges nothing."""
    monkeypatch.setenv(
        "AGENT_COMMS_AGENT_MODELS",
        "anthropic/claude-sonnet-4-5,anthropic/claude-opus-4-6,openai-codex/gpt-5.6-sol",
    )
    monkeypatch.setattr(InstalledHarness, "installed", classmethod(lambda cls: False))
    comms = Comms(CommsRoute(tmp_path / "comms"))
    comms.registry.declare(
        NativeThread("architect", frozenset({"comms"}), Checkout(tmp_path),
                     model=DeclaredModel("anthropic/claude-opus-4-6")),
        StoppedThreadStatus(),
    )
    comms.registry.declare(
        ExternalThread("cli", frozenset({"comms"}), Checkout(tmp_path)), NoBridgeThreadStatus())
    core = LocalCore(comms)

    # Every CLI answered: a read answers at once, each CLI as far as it has.
    asyncio.run(comms.configuration_catalogs.catalog_for(ModelSetting).choices(
        comms.threads.running_selection("architect")))
    native = picker_labels(ThreadModelState.read(core, "architect"))
    assert [label for label in native if label.startswith("✓ ")] == ["✓ anthropic/claude-opus-4-6"]
    assert [label for label in native if "↪ forks" in label] == ["  openai-codex/gpt-5.6-sol · ↪ forks"]

    # A thread on plain CLI inbox runs on no provider, so no pick forks it; the picker lists
    # providers, and plain CLI inbox is none.
    cli = picker_labels(ThreadModelState.read(core, "cli"))
    assert not [label for label in cli if label.startswith("✓ ")]
    assert not [label for label in cli if "↪ forks" in label]
