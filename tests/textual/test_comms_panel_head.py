"""Textual-facing: the thread sidebar's Comms panel opens with which bus, which thread and what
runs it, as Core answers for the bound thread; no other panel draws that report."""
from pathlib import Path

from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.threads import NativeThread
from support.textual_steps import select_thread_panel
from toad.client.coordination_panel import CoordinationStatusView
from toad.format_path import format_path
from toad.widgets.side_bar import PanelMenu, ThreadSidebar
from toad.widgets.thread_comms import CoordinationStatus, ThreadCommsSidebar


async def test_comms_panel_head_names_the_bound_thread_its_bus_and_what_runs_it(workspace):
    comms = workspace.comms
    comms.registry.declare(NativeThread("owner", frozenset({"team"}), Checkout(Path(workspace.project))))
    answer = comms.configuration.answer("owner")

    async with workspace.app(size=(130, 44)) as ui:
        app, _pilot = ui.textual
        main = app.selected_session
        await main.on_coordination_update(answer)
        sidebar = await ui.revealed(main.query_one(ThreadSidebar))
        menu = sidebar.query_one(PanelMenu)
        assert [entry.title for entry in menu.entries
                if isinstance(entry.widget, CoordinationStatusView)] == [], \
            "the coordination report is drawn as a panel of its own"
        comms_panel = await select_thread_panel(ui, sidebar, ThreadCommsSidebar)
        head = comms_panel.query_one(CoordinationStatus)
        expected = (f"Wire: {format_path(comms.root)} · persistent\n"
                    f"Thread: @owner\n"
                    f"{answer.connection.summary()}")
        await ui.until(lambda: str(head.render()) == expected, seconds=12,
                       why="the Comms panel head to show Core's answer for @owner")
        assert comms_panel.children[0] is head
        assert answer.connection_lines()[0] in str(head.tooltip)
