"""A target on the app's animation clock that decorates one Qt widget lives no longer than it.

The clock (`QtToadApp.animation_clock`, one QTimer on the window) outlives the widgets its
targets move: a conversation's history window or its queue rows are destroyed when the tab
closes or the app shuts down, while the window's timer still ticks. A tick that then asked the
widget anything (`isVisible` for the clock's cadence) read freed C++ memory: the shipped app
exited with SIGSEGV at shutdown. Each target binds itself to its widget here once: the widget's
`destroyed` stops every animation of the target on the clock, and a widget whose C++ side is
gone is never touched.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
import ctypes
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import shiboken6
from PySide6 import QtCore
from PySide6.QtGui import QScreen
from PySide6.QtWidgets import QWidget
from toad.client import platform as toad_platform
from ui_theme.clock import AnimationClock



class DisplayScreen(ABC):
    """Display screen queried for its refresh rate."""

    @abstractmethod
    def refresh_rate(self):
        ...

    @classmethod
    def from_optional(cls, value: QScreen | None) -> DisplayScreen:
        return AbsentDisplayScreen() if value is None else HeldDisplayScreen(value)


@dataclass(frozen=True)
class AbsentDisplayScreen(DisplayScreen):
    """Absent `DisplayScreen` carrying no value."""

    def refresh_rate(self):
        return 0.0


@dataclass(frozen=True)
class HeldDisplayScreen(DisplayScreen):
    """Held `DisplayScreen` carrying its present value."""

    value: QScreen

    def refresh_rate(self):
        return toad_platform.host.display_refresh_rate(self.value.refreshRate())


def frame_interval(screen: DisplayScreen) -> float:
    """Seconds between the frames `screen` shows: one over its refresh rate (a Pixel 8a's 120 Hz),
    or 60 Hz where it reports none (offscreen, some remote displays). Motion ticks at it
    (`ui_theme.effects.DisplayRate`); the window's clock and the activity sweep both read it here."""
    rate = screen.refresh_rate()
    return 1 / (rate if rate >= 20 else 60)


_qt_animation_interval_ms: int | None = None


def qt_animation_interval_ms() -> int | None:
    """The interval (ms) last applied to Qt's global `QUnifiedTimer`, if resolved."""
    return _qt_animation_interval_ms


@lru_cache(maxsize=1)
def _qt_unified_timer_api() -> tuple[object, object] | None:
    """Resolve Qt's `QUnifiedTimer::instance()` and `QUnifiedTimer::setTimingInterval(int)`
    from the ALREADY-LOADED `libQt6Core`. Qt 6.12 hardcodes `DEFAULT_TIMER_INTERVAL = 16` ms
    (60 Hz) for `QUnifiedTimer`, which caps `QScroller` kinetic touch scrolling and every
    `QAbstractAnimation` at 60 Hz even on a 120 Hz panel.

    On Android, Java loads Qt's real `libQt6Core_arm64-v8a.so` from `/data/app/.../lib/arm64/`
    while the wheel unpacks a duplicate copy under `site-packages/PySide6/Qt/lib/`. Trying the
    bare SONAME first with `RTLD_NOLOAD` guarantees we bind the live loaded library and never
    dlopen a second ghost copy whose `QUnifiedTimer` real Qt never ticks."""
    name = toad_platform.host.qt_core_library
    bundled = Path(QtCore.__file__).resolve().parent / "Qt" / "lib" / name
    # glibc & Android Bionic dlfcn.h define RTLD_NOLOAD == 0x4.
    noload_mode = ctypes.RTLD_LOCAL | 4
    candidates: tuple[tuple[str | None, int], ...] = (
        (name, noload_mode),
        (str(bundled), noload_mode),
        (name, ctypes.RTLD_LOCAL),
        (None, ctypes.RTLD_LOCAL),
    )
    for target, mode in candidates:
        try:
            lib = ctypes.CDLL(target, mode=mode)
            get_instance = lib._ZN13QUnifiedTimer8instanceEv
            set_interval = lib._ZN13QUnifiedTimer17setTimingIntervalEi
        except (OSError, AttributeError):
            continue
        get_instance.restype = ctypes.c_void_p
        get_instance.argtypes = []
        set_interval.restype = None
        set_interval.argtypes = [ctypes.c_void_p, ctypes.c_int]
        return get_instance, set_interval
    return None


def sync_qt_animation_interval(seconds: float) -> int | None:
    """Drive Qt's global `QUnifiedTimer` (which ticks `QScroller` kinetic scrolling and
    `QAbstractAnimation`) at the active screen's frame interval (8 ms on a 120 Hz Pixel 8a,
    16 ms on a 60 Hz display — floored so rounding never under-ticks 60 Hz to 17 ms / 58.8 Hz)."""
    global _qt_animation_interval_ms
    api = _qt_unified_timer_api()
    if api is None:
        return None
    get_instance, set_interval = api
    timer_ptr = get_instance()
    if not timer_ptr:
        return None
    interval_ms = max(1, int(seconds * 1000))
    set_interval(timer_ptr, interval_ms)
    _qt_animation_interval_ms = interval_ms
    return interval_ms


class WidgetAnimation:
    """A clock target whose frames move `widget`, alive on the clock only while the widget is."""

    widget: QWidget

    def bind_widget(self, widget: QWidget, clock: AnimationClock) -> None:
        """Bind before the first `clock.start`: the widget's destruction stops this target."""
        self.widget = widget
        widget.destroyed.connect(lambda *_: clock.stop(self))

    @property
    def widget_alive(self) -> bool:
        return shiboken6.isValid(self.widget)

    @property
    def animation_visible(self) -> bool:
        return self.widget_alive and self.widget.isVisible()
