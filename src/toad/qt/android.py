"""The APK's start: Toad's Qt client on this phone, on the first bus it holds.

The APK's ``main.py`` (``release-ops android``) enters the APK's environment
(``pyqt_reactive.android.enter_apk_environment``) and then runs ``main`` here.
"""

import os
import sys
import threading
import time
import traceback

import toad
from agent_comms.projects.checkouts import Checkout
from agent_comms.transport.connector_profile import UiConnectionProfile
from pyqt_reactive.android import (
    ApkStorageLayout,
    SessionRecord,
    SuspendedMemory,
    configure_surface_format,
    fonts_in_points,
    whole_pixel_ratio,
)
from ui_theme.scheme import ColourScheme

from toad import paths
from toad.client.bus_selection import BusChoice, held_profile_path, hold_ui_profile
from toad.client.connection import RemoteCoreConnection
from toad.fatal_trace import FatalTrace
from toad.heap import HEAP
from toad.qt.frame_probe import FrameProbe
from toad.qt.client_start import run_qt_loop, serve
from toad.qt.splash import QtSplash
from toad.qt.theme import current_scheme

LAYOUT = ApkStorageLayout.from_package_file(toad.__file__)
BUNDLED_PROFILE = LAYOUT.bundled_profile_path


def held_connection() -> RemoteCoreConnection:
    """The bus this APK was built for, as the terminal app opens the connection it was
    launched with: the held profile for the bundled profile's endpoint. Held buses are
    listed by file name, so the first of them was whichever host sorts first (laptop before
    ts-gaming), and a bus the reader once switched to became every later launch's. On first
    start the bundled profile is held the way any given profile is held
    (`agent-comms-connector hold-ui`), so the welcome lists it beside the tailnet's buses and
    a reader can forget it; with it forgotten, the first bus still held opens.

    If every held profile has expired (including the bundled one), skip re-holding an
    already-expired bundled profile and open the bundled profile directly so the window
    reaches the sidebar/bus picker instead of crashing on FileExistsError or IndexError.
    """
    # The APK unpacks its files readable by the app; a held credential is the app's alone.
    BUNDLED_PROFILE.chmod(0o600)
    bundled = UiConnectionProfile.read(BUNDLED_PROFILE)
    now = time.time()
    if not BusChoice.held(now) and bundled.credential.expires_at > now:
        if not held_profile_path(bundled).exists():
            hold_ui_profile(bundled)
    held = BusChoice.held(now)
    if not held:
        return RemoteCoreConnection.read(BUNDLED_PROFILE)
    chosen = next(
        (bus for bus in held if bus.profile.profile.endpoint.url == bundled.endpoint.url),
        held[0],
    )
    return RemoteCoreConnection.read(chosen.profile.path)


def serve_held(scheme: ColourScheme) -> None:
    """Serve the held bus until the application ends."""
    run_qt_loop(serve(held_connection(), Checkout(LAYOUT.app_dir), scheme))


def _install_excepthook() -> None:
    """Belt and suspenders beside the except BaseException clause below: a Qt slot that
    raises on Android bypasses the asyncio loop's except, and sys.__excepthook__ prints to
    stderr that nothing reads. This hook also saves and posts every uncaught exception,
    so the traceback leaves the device even when the crash is a direct Qt kill."""
    previous = sys.excepthook

    def hook(kind: type[BaseException], value: BaseException, tb) -> None:
        try:
            saved_path = paths.save_error(value, "android_uncaught")
            from toad.client.host import post_crash_to_sink

            threading.Thread(
                target=post_crash_to_sink,
                args=(saved_path, "android_uncaught", f"Toad uncaught: {kind.__name__}"),
                daemon=True,
            ).start()
        except Exception as error:  # the hook must not raise, or Python's default handler aborts
            sys.stderr.write(f"android excepthook report failed: {error!r}\n")
        previous(kind, value, tb)

    sys.excepthook = hook


def load_client():
    """Load the client (Core's wire records, the transport, every view): most of a start.
    The first frame is up by now. The APK's closure and its checks load it through this
    same call, so what they bundle and check is what runs. Answers the function that
    serves the held bus."""
    with HEAP.loading():
        pass

    return serve_held


def main() -> None:
    FatalTrace.enabled()
    _install_excepthook()
    whole_pixel_ratio()
    configure_surface_format()
    application = FrameProbe.application(sys.argv[:1])
    fonts_in_points()
    session = SessionRecord(LAYOUT.lifecycle_log_path, started_at=time.time())
    application.applicationStateChanged.connect(session.changed)
    memory = SuspendedMemory()
    application.applicationStateChanged.connect(memory.changed)
    scheme = current_scheme(os.environ)
    QtSplash.shown(application, scheme)
    try:
        load_client()(scheme)
    except BaseException as failure:
        session.ended(f"failed {type(failure).__name__}")
        report = traceback.format_exc()
        print(report, file=sys.stderr, flush=True)
        saved_path = paths.save_error(failure, "android_startup")
        from toad.client.host import post_crash_to_sink

        post_crash_to_sink(
            saved_path, "android_startup", f"Toad startup crash: {type(failure).__name__}"
        )
        raise
    session.ended("closed")
