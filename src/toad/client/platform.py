"""The operating system Toad runs on, and the desktop notifier it offers."""

from __future__ import annotations

import os
from functools import partial
from pathlib import Path
import platform
import shlex
from typing import ClassVar, Literal, Mapping

from agent_comms.errors import RelationViolationError
from metaclass_registry.declared_family import DeclaredFamily
from toad.client.input_modality import InputModality, KeyboardInput, TouchInput

type OS = Literal["linux", "macos", "windows", "android", "*"]


class DesktopService:
    """The platform's notification service, as notifypy detects it."""

    def notification(self):
        from notifypy import Notify

        return Notify()

    def send(self, app, notification) -> DesktopService:
        notification.send()
        return self


class DBusDesktop(DesktopService):
    """notifypy's notify-send path inherits Toad's terminal as stderr; its D-Bus
    notifier starts no child process that could write over the TUI."""

    def notification(self):
        from notifypy import Notify
        from notifypy.os_notifiers.linux import LinuxNotifier

        return Notify(use_custom_notifier=LinuxNotifier)


class UncheckedDBusDesktop(DBusDesktop):
    """Asks the session bus once whether anything serves notifications, because
    notifypy's D-Bus notifier reports an error reply as a delivery."""

    name: ClassVar[str] = "org.freedesktop.Notifications"

    def send(self, app, notification) -> DesktopService:
        return self.served(app).send(app, notification)

    def served(self, app) -> DesktopService:
        from jeepney import DBusAddress, new_method_call
        from jeepney.io.blocking import open_dbus_connection

        bus = DBusAddress("/org/freedesktop/DBus", bus_name="org.freedesktop.DBus",
                          interface="org.freedesktop.DBus")
        try:
            with open_dbus_connection(bus="SESSION") as connection:
                owned = connection.send_and_get_reply(
                    new_method_call(bus, "NameHasOwner", "s", (self.name,)), timeout=2).body[0]
                activatable = self.name in connection.send_and_get_reply(
                    new_method_call(bus, "ListActivatableNames"), timeout=2).body[0]
        except OSError:
            owned = activatable = False
        if owned or activatable:
            return DBusDesktop()
        app.schedule_ui(partial(
            app.notify,
            "Desktop notifications are off for this session: no notification daemon is running.",
            severity="warning",
        ))
        return AbsentDesktop()


class AbsentDesktop(DesktopService):
    """Nothing serves notifications; asking again per message only fails again."""

    def send(self, app, notification) -> DesktopService:
        return self


class Platform(DeclaredFamily, affix="Platform"):
    """The operating system Toad runs on; each member owns what differs there."""

    system: ClassVar[str]
    key: ClassVar[OS]
    application_name: ClassVar[str] = "Toad"
    auto_focus_composer: ClassVar[bool] = True
    input_modality: ClassVar[type[InputModality]] = KeyboardInput
    has_desktop_tools: ClassVar[bool] = True
    file_manager_opener: ClassVar[str] = "xdg-open"
    qt_core_library: ClassVar[str] = "libQt6Core.so.6"

    @classmethod
    def select[V](cls, matrix: Mapping[OS, V]) -> V | None:
        """The catalog's exact platform entry, or its declared wildcard."""
        return matrix.get(cls.key, matrix.get("*"))

    @classmethod
    def display_refresh_rate(cls, reported_hz: float) -> float:
        """Effective display refresh rate (Hz) for animation and scroller pacing."""
        return reported_hz

    @classmethod
    def desktop(cls) -> DesktopService:
        return DesktopService()

    @classmethod
    def open_window(cls, window) -> None:
        """A desktop opens Toad's window phone-shaped; the user resizes it from there."""
        window.resize(420, 820)
        window.show()

    @classmethod
    def in_terminal(
        cls, command: tuple[str, ...], environment: Mapping[str, str] = os.environ,
    ) -> tuple[str, ...]:
        """``command`` run in a terminal window of its own, for a person to answer. A platform
        that opens none asks for the program to be run where it can be."""
        raise RelationViolationError(
            f"{cls.system or 'This system'} opens no terminal for {shlex.join(command)}; run it in one.")

    @classmethod
    def decode(cls, system: str) -> type[Platform]:
        """`platform.system()` names the member; anything undeclared is unknown."""
        return next((member for member in cls.members_with(Platform) if member.system == system), UnknownPlatform)


class LinuxPlatform(Platform):
    system = "Linux"
    key = "linux"

    @classmethod
    def in_terminal(
        cls, command: tuple[str, ...], environment: Mapping[str, str] = os.environ,
    ) -> tuple[str, ...]:
        """The desktop's chosen terminal (`$TERMINAL`), which every Linux terminal starts a
        command in with `-e`."""
        return (environment["TERMINAL"], "-e", *command)

    @classmethod
    def desktop(cls) -> DesktopService:
        return UncheckedDBusDesktop()


class AndroidPlatform(Platform):
    system = "Android"
    key = "android"
    auto_focus_composer = False
    input_modality = TouchInput
    has_desktop_tools = False
    qt_core_library = "libQt6Core_arm64-v8a.so"

    @classmethod
    def display_refresh_rate(cls, reported_hz: float) -> float:
        """Honor the refresh rate `ToadActivity.requestHighRefreshRate` negotiated on the
        Android display (e.g. 120 Hz on Pixel 8a), because `QAndroidPlatformScreen` reads
        `Display.getRefreshRate()` once at startup while idle at 60 Hz and never refreshes it."""
        inset_file = os.environ.get("TOAD_IME_INSET_FILE")
        if inset_file:
            refresh_file = Path(inset_file).with_name("display_refresh_hz")
            if refresh_file.is_file():
                try:
                    target_hz = float(refresh_file.read_text(encoding="ascii").strip())
                except (OSError, ValueError):
                    target_hz = 0.0
                if target_hz > reported_hz:
                    return target_hz
        return reported_hz

    @classmethod
    def open_window(cls, window) -> None:
        """A phone's window is the screen, minus the system bars, at whatever size and
        orientation the phone has."""
        window.showMaximized()


class MacPlatform(Platform):
    system = "Darwin"
    key = "macos"
    application_name = "🐸 Toad"
    file_manager_opener = "open"
    qt_core_library = "QtCore"


class WindowsPlatform(Platform):
    system = "Windows"
    key = "windows"


class UnknownPlatform(Platform):
    """A system Toad has no declaration for: the base defaults and the catalog wildcard."""

    system = ""
    key = "*"
    has_desktop_tools = False


host: type[Platform] = Platform.decode(platform.system())
