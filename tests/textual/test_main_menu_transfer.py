"""Textual-facing: the main menu button opens Toad's menu and its dialogs drive Core's wire export and stopped-thread import."""

import json
from pathlib import Path

import pytest
from agent_comms.installer.harness_install import OpenCodeHarness
from agent_comms.messaging.exporting import (
    EverythingScope,
    FullLimit,
    JsonlFormat,
    TextFormat,
)
from agent_comms.messaging.messages import InfoKind, Message, PublicRecord
from agent_comms.transport.progress import WireExportCancelled, WireExportProgress
from support.applications import record_notifications
from support.workspace import Workspace

from toad.screens.bus_choice import BusChoices
from toad.client.application_actions import ApplicationAction, ApplicationMenuBranch
from toad.widgets.comms_menu import ContextMenu
from toad.client.transfer_forms import (
    ChannelScopeInput,
    EverythingScopeInput,
    JsonlFormatInput,
    TextFormatInput,
)
from toad.client.transfers import WireExportRequest
from toad.forms.editors import ChoicesEditor, StrEditor
from toad.widgets.comms_transfer import (
    CancelExportButton,
    ThreadImportDialog,
    WireExportDialog,
    WireExportProgressView,
)
from toad.widgets.side_bar import (
    BackTabButton,
    ForwardTabButton,
    MainMenuButton,
    TabHistoryControls,
)


async def open_main_menu(ui):
    app, _ = ui.textual
    await ui.until(lambda: app.screen.query_one_optional(MainMenuButton) is not None, why="the main menu button")
    app.screen.query_one(MainMenuButton).open_menu()
    await ui.until(lambda: isinstance(app.screen, ContextMenu), why="the menu")
    # The menu's native option list takes focus with its first choice highlighted.
    menu = app.screen
    await ui.until(lambda: menu.focused is menu.options and menu.options.highlighted == 0,
                   why="the menu's first choice focused")
    return menu


def _expected_menu_labels(app) -> list[str]:
    return [
        f"{item.title} ▸" if isinstance(item, ApplicationMenuBranch) else item[1]
        for item in ApplicationAction.menu_tree(app)
    ]


async def choose(ui, menu, *path: str):
    """The menu shows top-level actions and auto-discovered nested submenus in declaration
    order; walk ``path`` with arrow keys and enter, as a user does."""
    app, _ = ui.textual
    options = menu.options
    shown = [str(options.get_option_at_index(i).prompt) for i in range(options.option_count)]
    assert shown == _expected_menu_labels(app)
    assert shown[-1] == "Quit"
    for depth, label in enumerate(path):
        if depth > 0:
            await ui.until(lambda prev=menu: isinstance(app.screen, ContextMenu) and app.screen is not prev,
                           why=f"submenu for {path[depth - 1]}")
            menu = app.screen
            await ui.until(lambda m=menu: m.focused is m.options and m.options.highlighted == 0,
                           why="submenu focused")
            options = menu.options
            shown = [str(options.get_option_at_index(i).prompt) for i in range(options.option_count)]
        await ui.press(*["down"] * shown.index(label), "enter")


async def test_main_menu_sits_left_of_back_and_forward(workspace):
    async with workspace.app(size=(110, 40)) as ui:
        app, _ = ui.textual
        controls = app.screen.query_one(TabHistoryControls)
        assert [type(item) for item in controls.children] == [
            MainMenuButton, BackTabButton, ForwardTabButton,
        ], "Main menu must be left of Back and Forward"


async def test_main_menu_opens_and_dismisses_the_bus_picker(workspace):
    async with workspace.app(size=(110, 40)) as ui:
        app, _ = ui.textual
        await choose(ui, await open_main_menu(ui), "Bus ▸", "Switch bus")
        await ui.until(lambda: isinstance(app.screen, BusChoices), why="the bus picker")
        await ui.press("escape")
        await ui.until(lambda: not isinstance(app.screen, BusChoices), why="return from the picker")


async def test_main_menu_exports_the_wire_as_jsonl(workspace):
    workspace.thread("sender")
    workspace.comms.messaging.send("sender", "#all", "exported message")
    destination = workspace.project / "export.jsonl"
    async with workspace.app(size=(110, 40)) as ui:
        app, _ = ui.textual
        record_notifications(app)
        # Core 95b517678 deleted the scope's construction refusal on purpose: the
        # export operation resolves the channel and refuses an unknown one.
        await choose(ui, await open_main_menu(ui), "Import / Export ▸", WireExportRequest.title)
        await ui.until(lambda: isinstance(app.screen, WireExportDialog), why="the export dialog")
        app.screen.form.values["scope"].query_one(ChoicesEditor).value = ChannelScopeInput
        async with ui.reporting_error():
            await app.screen.confirm()
            await ui.until(lambda: any(note.title == WireExportRequest.failure_title and "Unknown channel" in note.message
                                       for note in app._notifications), why="the export refusal")
        assert not app.screen.query(WireExportProgressView), "the failed export must remove its progress resource"
        await choose(ui, await open_main_menu(ui), "Import / Export ▸", WireExportRequest.title)
        await ui.until(lambda: isinstance(app.screen, WireExportDialog), why="the export dialog")
        dialog = app.screen
        dialog.form.values["scope"].query_one(ChoicesEditor).value = EverythingScopeInput
        dialog.form.values["destination"].query_one(StrEditor).value = str(destination)
        await dialog.confirm()
        await ui.until(destination.exists, seconds=10, why="the export file")
        rows = [json.loads(line) for line in destination.read_text().splitlines()]
        assert rows[0]["record"] == "header"
        assert [row["message"]["text"] for row in rows[1:]] == ["exported message"]
        await ui.until(lambda: any(note.title == "Export" and str(destination) in note.message
                                   for note in app._notifications), why="the completed export notification")
        assert not app.screen.query(WireExportProgressView), "completion removes the actual progress widget"


async def test_main_menu_imports_a_session_as_a_stopped_thread(workspace):
    source = workspace.project / "source.json"
    source.write_text(json.dumps({
        "info": {"id": "ses_test", "directory": str(workspace.project), "title": "Imported session"},
        # OpenCode's saved export as Core declares it (05274ec7d).
        "messages": [{"info": {"id": "user", "sessionID": "ses_test", "role": "user", "time": {"created": 1}},
                      "parts": [{"id": "user-0", "sessionID": "ses_test", "messageID": "user",
                                 "type": "text", "text": "Imported history"}]}],
    }))
    comms = workspace.comms
    async with workspace.app(size=(110, 40)) as ui:
        record_notifications(ui.textual[0])
        menu = await open_main_menu(ui)
        await choose(ui, menu, "Import / Export ▸", "Import thread…")
        await ui.until(lambda: isinstance(ui.textual[0].screen, ThreadImportDialog), why="the import dialog")
        dialog = ui.textual[0].screen
        # 23331e21 replaced the deleted ImportFormat with Core's Harness family on purpose.
        dialog.form.values["harness"].query_one(ChoicesEditor).value = OpenCodeHarness
        dialog.form.values["source"].query_one(StrEditor).value = str(source)
        dialog.form.values["name"].query_one(StrEditor).value = "imported"
        await dialog.confirm()
        await ui.until(lambda: comms.registry.snapshot().taken("imported"), seconds=10, why="the imported thread")
        thread = comms.registry.require("imported")
        assert comms.registry.status(thread.name).is_stopped()
        assert "Imported history" in Path(thread.runtime.path).read_text()
        await ui.until(lambda: any(note.title == "Import thread" and "@imported" in note.message
                                   for note in ui.textual[0]._notifications), why="the import completion")
        assert not ui.textual[0].screen.query(WireExportProgressView), "imports do not allocate export cancellation"


async def test_export_format_updates_only_the_generated_destination(workspace):
    async with workspace.app(size=(110, 40)) as ui:
        app, _ = ui.textual
        await choose(ui, await open_main_menu(ui), "Import / Export ▸", WireExportRequest.title)
        await ui.until(lambda: isinstance(app.screen, WireExportDialog), why="the export dialog")
        dialog = app.screen
        format_editor = dialog.form.values["format"].query_one(ChoicesEditor)
        destination_editor = dialog.form.values["destination"].query_one(StrEditor)
        assert format_editor.selection is JsonlFormatInput
        format_editor.value = TextFormatInput
        await ui.until(lambda: destination_editor.value == str(TextFormatInput.destination(dialog.destination_stem)),
                       why="the text format's generated destination")
        custom = str(workspace.project / "custom-output.log")
        destination_editor.value = custom
        format_editor.value = JsonlFormatInput
        await ui.press("tab")
        assert format_editor.selection is JsonlFormatInput
        assert destination_editor.value == custom, "format changes must retain the user's chosen path"


async def test_export_progress_presents_counters_and_native_cancel(workspace):
    """Exercise the real progress capability/view, not exporter or staging acceptance."""
    async with workspace.app(size=(110, 40)) as ui:
        app, _ = ui.textual
        request = WireExportRequest(workspace.project / "unused.jsonl", JsonlFormat(), EverythingScope(), FullLimit())
        async with request.progress(app) as observer:
            progress = app.screen.query_one(WireExportProgressView)
            assert observer is progress
            observer.advanced(WireExportProgress(bytes_written=4096, messages_written=7))
            await ui.until_shows("7 messages · 4,096 bytes written")
            await ui.click("Cancel export")
            await ui.until(progress.cancelled, why="the exporter's actual cancellation event")
            assert progress.query_one(CancelExportButton).disabled
            with pytest.raises(WireExportCancelled):
                observer.check()
        assert progress.parent is None, "the actual mounted resource must be detached"
        assert not app.screen.query(WireExportProgressView)
        assert not request.destination.exists(), "this case supplies progress observations, never a fake export"


@pytest.mark.parametrize("close_app", (False, True), ids=("native-cancel", "app-close"))
async def test_running_export_retires_writer_and_staging(workspace: Workspace, close_app: bool):
    """A real indexed wire and real writer, without replacing exporter or preparation methods."""
    workspace.thread("sender")
    wire = workspace.comms.bus.bus
    payload = "running-export-row " + "x" * 32768
    for _ in range(2048):
        wire.append(lambda seq, db: PublicRecord.from_message(
            Message("sender", "#all", payload, InfoKind, seq=seq)))
    print("Seeded 2048 indexed wire records for running-writer acceptance", flush=True)
    destination = workspace.project / "running-export.txt"
    protected = workspace.project / "existing-export.txt"
    protected.write_bytes(b"preserve the existing destination\n")
    original = protected.read_bytes()

    async with workspace.app(size=(110, 40)) as ui:
        app, _ = ui.textual
        record_notifications(app)
        access = app.coordination_access
        selected = access.selected(access.observation.observed().root)
        async with ui.reporting_error():
            app.transfer_submitted(selected, WireExportRequest(
                protected, TextFormat(), EverythingScope(), FullLimit()))
            await ui.until(lambda: any(note.title == WireExportRequest.failure_title for note in app._notifications),
                           why="refusal of the pre-existing destination")
        assert protected.read_bytes() == original
        assert not list(protected.parent.glob(".existing-export.txt.*.tmp"))

        request = WireExportRequest(destination, TextFormat(), EverythingScope(), FullLimit())
        worker = app.run_worker(request.execute(app, selected),
                                group=type(request).declared_name, exclusive=True)

        def writing() -> bool:
            assert not destination.exists(), "the case must reach the writer before publication"
            return any(path.stat().st_size > 65536
                       for path in destination.parent.glob(".running-export.txt.*.tmp"))

        await ui.until(writing, why="actual bytes flushed to the writer's private stage")
        progress = app.screen.query_one(WireExportProgressView)
        assert not worker.is_finished
        # Ordinary wire traffic still uses the authoritative publisher while
        # the export holds its fixed read snapshot and streams the old rows.
        sent = workspace.comms.messaging.send("sender", "#all", "sent during export").message
        assert wire.lookup(sent.seq).body == "sent during export"
        assert not worker.is_finished, "the ordinary send must overlap the running writer"
        print("Observed live staging and an overlapping ordinary send", flush=True)
        if close_app:
            app.exit()
        else:
            # The separate view case checks the pointer path; this invokes the
            # same native Button activation while the actual writer is alive.
            progress.query_one(CancelExportButton).press()
            await ui.until(lambda: worker.is_finished, why="the real cancelled writer to finish")
            assert progress.cancelled()
            await ui.until(lambda: any(note.message == "Export cancelled"
                                      for note in app._notifications), why="actual export cancellation")
            assert progress.parent is None

    assert worker.is_finished, "application release must join accepted export work"
    assert not destination.exists(), "cancel/close must not publish the interrupted export"
    assert not list(destination.parent.glob(".running-export.txt.*.tmp")), "private staging must unwind"
    assert protected.read_bytes() == original
    print("Writer finished; private staging removed; existing destination unchanged", flush=True)
