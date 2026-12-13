"""Start the Qt client on the Core its arguments select, as Toad's terminal launch does:
`python -m toad.qt.main [--comms-profile PROFILE | --comms-root ROOT] [--open NAME] [PROJECT] [--agent NAME]`.

This module is the desktop entry and imports only what Qt's first frame needs: the frame is
painted (`QtSplash`), then the client loads and serves (`toad.qt.client_start`)."""

from __future__ import annotations

import os
import sys
from importlib import import_module

from toad.fatal_trace import FatalTrace
from toad.heap import HEAP
from toad.qt.frame_probe import FrameProbe
from toad.qt.splash import QtSplash
from toad.qt.theme import current_scheme


def main(arguments: list[str] = sys.argv) -> None:
    FatalTrace.enabled()  # before Qt: a native crash anywhere after this leaves every thread's stack
    application = FrameProbe.application(arguments[:1])
    scheme = current_scheme(os.environ)
    QtSplash.shown(application, scheme)
    # Paint before loading the desktop's route selection and client. Android uses the
    # shared client directly, without importing the desktop's local Core connection.
    with HEAP.loading():
        desktop = import_module("toad.qt.desktop_start")

    desktop.serve_launch(arguments[1:], scheme)


if __name__ == "__main__":
    main()
