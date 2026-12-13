"""Desktop argument and Core selection, loaded after the first native frame."""

from __future__ import annotations

import argparse
from pathlib import Path

from agent_comms.projects.checkouts import Checkout
from toad.client.local_connection import ClientLaunch
from toad.qt.client_start import run_qt_loop, serve
from ui_theme.scheme import ColourScheme

def serve_launch(own: list[str], scheme: ColourScheme) -> None:
    """Select the desktop's Core and conversation, then serve its project and agent.

    Route and conversation arguments are consumed before the desktop-only parser runs.
    """
    launch = ClientLaunch.startup(own)
    parser = argparse.ArgumentParser(prog="toad.qt.main")
    parser.add_argument("project", type=Path, nargs="?", default=Path.home())
    parser.add_argument("-a", "--agent", default="", help="The agent New Session starts, as Toad's -a.")
    options = parser.parse_args(own)
    run_qt_loop(serve(launch.connection, Checkout(options.project), scheme, options.agent, launch.opening)).finish()
