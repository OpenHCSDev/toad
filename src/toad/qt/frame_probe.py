"""How responsive the GUI thread is, measured where it runs: off unless asked for.

`TOAD_FRAME_PROBE=1` in the environment, or a `frame-probe` file in Toad's state folder,
starts one probe for the process. A phone without a shell environment asks for it with
`adb shell run-as org.toadcomms.toadcomms touch files/state/toad/frame-probe` and a relaunch;
the probe then writes to `files/state/toad/logs/frame-probe.log` (on a desktop,
`<XDG_STATE_HOME>/toad/logs/frame-probe.log`). Every few seconds it writes a summary line:

- **stalls**: a 10 ms timer's lateness. Every tick that arrives more than a frame late is
  time the event loop spent elsewhere, so the largest lateness is the worst stall a
  scroll or an animation suffered;
- **collector pauses**: each of Python's garbage collections, timed from start to stop;
- **key latency**: from a key press or a soft keyboard's input-method event reaching the
  application to the next paint of the widget it was delivered to, which is when the typed
  glyph is on screen.

And it writes one `slow` line for every piece of work over `SLOW_MS` that held the thread,
naming what it was, so a stall in the summary has its cause beside it:

- a **Qt event** delivered to a receiver (a tap, a key, a paint, a resize), timed over its
  whole delivery by `ProbedApplication.notify`, with the receiver's class and object name;
- an **asyncio callback** (qasync runs them from Qt timer events), timed by `install_timed_handles`,
  naming the task (an operation's task is named for its `OperationKind`) and its coroutine.

A delivery that contains a slow callback, or a slow nested delivery, is written after it, so
the innermost named work comes first.

With each summary it writes two `hot` lines from `StackSampler`, a thread that reads the GUI
thread's Python stack every few milliseconds: the functions it was most often in (`leaf`),
and the innermost Toad function on the stack (`toad`), each as a share of the samples. A
sample whose stack ends where Qt's event loop was entered is Qt's own time (waiting, or
painting and laying out in C++), so the line says whether a busy loop is Python or Qt, and
names the Python. It is what a profiler would say, on a phone that has none.

And one `spent` line: the span's costliest outermost Qt events, each as
`Type/ReceiverClass deliveries x total ms`, then every paint event's count and time. Qt paints
a window's widgets and shows the frame inside the `UpdateRequest` it delivers to the window, so
that row's time less the paints' is what showing the frames cost. A `frames` line splits
the frames by how much of the window the box around their paints covers (`FRAME_SIZES`), each
with its mean time and its mean time without the paints. A `display` line, once for each
window, says what its frames are drawn into and shown on. A `loop` line names the costliest
asyncio work the same way: each coroutine's steps and each plain callback's runs.

The probe only observes; nothing reads its numbers back into the app.
"""

from __future__ import annotations

import asyncio
import gc
import inspect
import os
import sys
import threading
import time
import types
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRect, Qt, QTimer
from PySide6.QtGui import QFontMetricsF
from PySide6.QtWidgets import QApplication, QWidget

from toad import paths
from toad.client import platform as toad_platform
from toad.qt.qt_types import qimage_format
from toad.qt.widget_animation import qt_animation_interval_ms
from collections import Counter




class FrameWork:
    """What a frame does, counted: the Python functions it enters and the Qt calls it makes.

    A time says how fast this machine did a frame's work; a count says what the work was,
    and is the same on a desktop and a phone. A desktop paints a row that lays its text out
    again, reads its model and builds its fonts for every frame in a fraction of a
    millisecond, so a time there never said that a frame in which no data changed was
    deriving anything (Tristan, 2026-11-22: "the computer is too fast and it's masking bad
    architecture"). A frame draws what was prepared when the data changed: the calls it
    makes beyond drawing are what this names.

    Asked for with `TOAD_FRAME_WORK=1` or a `frame-work` file beside `frame-probe`, since
    counting every call slows the frame it counts. The summary's `work` line gives, per
    frame, the Python functions entered and the calls into Qt (and other C functions), then
    the ones entered most."""

    NAMED = 12

    def __init__(self) -> None:
        self.frames = 0
        # Per entry (a Python function Qt itself called: a paintEvent, a delegate's paint, a
        # model's data): how often Qt entered it, the Python functions entered under it and
        # the calls into Qt and other C functions made under it.
        self.entries: dict[object, list[int]] = {}
        self.entry: list[int] | None = None
        self.depth = 0
        self.outside: object = None

    @classmethod
    def requested(cls) -> bool:
        return bool(os.environ.get("TOAD_FRAME_WORK")) or (paths.get_state() / "frame-work").is_file()

    def began(self, outside: object) -> None:
        """Count from here; ``outside`` is the code of the function delivering the event,
        whose direct callees are the entries."""
        self.outside, self.entry, self.depth = outside, None, 0
        sys.setprofile(self.counted)

    def ended(self) -> None:
        sys.setprofile(None)
        self.frames += 1

    def counted(self, frame, event: str, arg: object) -> None:
        if event == "call":
            if self.entry is None:
                # The delivering function delivers the frame's own events too (each widget's
                # paint), from inside itself: it is never an entry, and what it calls is.
                if frame.f_code is self.outside or frame.f_back is None or frame.f_back.f_code is not self.outside:
                    return
                self.entry = self.entries.setdefault(frame.f_code, [0, 0, 0])
                self.entry[0] += 1
            self.depth += 1
            self.entry[1] += 1
        elif event == "return":
            if self.entry is not None:
                self.depth -= 1
                if not self.depth:
                    self.entry = None
        elif event == "c_call" and self.entry is not None:
            self.entry[2] += 1

    @staticmethod
    def named(code: object) -> str:
        return f"{Path(code.co_filename).stem}.{code.co_qualname}"

    def line(self) -> str:
        """`work frames=N python=P/frame qt=Q/frame | entry ExP+Q ...`: per frame, the Python
        functions entered and the C calls made; then, for the entries that did most, how
        often a frame entered each (E) and the Python (P) and C (Q) calls under it."""
        frames = max(1, self.frames)
        most = sorted(self.entries.items(), key=lambda entry: -(entry[1][1] + entry[1][2]))[:self.NAMED]
        entries = " ".join(f"{self.named(code)} {entered / frames:.1f}x{python / frames:.0f}+{native / frames:.0f}"
                           for code, (entered, python, native) in most)
        return (f"work frames={self.frames} python={sum(entry[1] for entry in self.entries.values()) / frames:.1f}/frame "
                f"qt={sum(entry[2] for entry in self.entries.values()) / frames:.1f}/frame | {entries or '(none)'}")

    def measured(self) -> dict[str, dict[str, float]]:
        """Per entry, by name: how often a frame entered it, and the Python functions entered
        and the C calls made under one entry of it."""
        frames = max(1, self.frames)
        by_name: dict[str, list[int]] = {}
        for code, counts in self.entries.items():
            total = by_name.setdefault(self.named(code), [0, 0, 0])
            for place, count in enumerate(counts):
                total[place] += count
        return {name: {"entries_per_frame": round(entered / frames, 2),
                       "python_per_entry": round(python / entered, 1),
                       "c_per_entry": round(native / entered, 1)}
                for name, (entered, python, native) in sorted(by_name.items())}

    def reset(self) -> None:
        self.frames = 0
        self.entries.clear()

class StackSampler(threading.Thread):
    """Where one thread's Python is, read from another thread every `EVERY` seconds: a
    frontend's frame probe names what held the thread that draws.

    `sys._current_frames` answers each thread's innermost Python frame without stopping it.
    While the thread runs native code (an event loop waiting, a toolkit's paint or layout),
    its innermost Python frame is the one that called into it, so those samples name that
    caller: the frame that entered the event loop for waiting and for work the toolkit
    started itself, a Toad function for a native call it made.
    """

    EVERY = 0.004
    NAMED = 14

    def __init__(self, thread: int) -> None:
        super().__init__(name="stack-sampler", daemon=True)
        self.thread = thread
        self.samples = 0
        self.leaves: Counter[str] = Counter()
        self.within: Counter[str] = Counter()
        self.counted = threading.Lock()
        self.start()

    @staticmethod
    def named(code) -> str:
        return f"{Path(code.co_filename).stem}.{code.co_qualname}"

    def run(self) -> None:
        marker = f"{os.sep}toad{os.sep}"
        while True:
            time.sleep(self.EVERY)
            names = self.read(marker)
            if names is None:
                return
            leaf, within = names
            with self.counted:
                self.samples += 1
                self.leaves[leaf] += 1
                self.within[within] += 1

    def read(self, marker: str) -> tuple[str, str] | None:
        """The names only, with no frame kept past this call. A frame object still referenced
        when its function returns keeps that call's locals alive, and a paint's local is its
        QPainter: a sampler that held one frame across its sleep left painters open on
        widgets Qt had finished painting, and Qt crashed in its next timer. Nothing here
        waits, so the sampled thread does not run between the frame being read and released."""
        frame = sys._current_frames().get(self.thread)
        if frame is None:
            return None
        leaf = self.named(frame.f_code)
        while frame is not None and marker not in frame.f_code.co_filename:
            frame = frame.f_back
        within = self.named(frame.f_code) if frame is not None else "(none)"
        del frame
        return leaf, within

    def taken(self) -> tuple[str, ...]:
        """The span's two lines, and a fresh count."""
        with self.counted:
            samples, leaves, within = self.samples, self.leaves, self.within
            self.samples, self.leaves, self.within = 0, Counter(), Counter()
        if not samples:
            return ()

        def shares(counts: Counter[str]) -> str:
            # To a tenth: on a phone the Python that matters is many functions under 1% each.
            return " ".join(f"{name}:{100 * count / samples:.1f}" for name, count in counts.most_common(self.NAMED))
        return (f"samples={samples} leaf% {shares(leaves)}", f"samples={samples} toad% {shares(within)}")

class FrameProbe(QObject):
    INTERVAL_MS = 10
    REPORT_SECONDS = 5.0
    SLOW_MS = 100.0
    STALL_BUCKETS = (16, 33, 50, 100, 200, 500, 1000)
    INPUT_EVENTS = (QEvent.Type.KeyPress, QEvent.Type.InputMethod)

    def __init__(self, application: QApplication, sink: Path) -> None:
        super().__init__(application)
        self.sink = sink.open("a", buffering=1)
        self.work = FrameWork() if FrameWork.requested() else None
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.PreciseTimer)
        self.timer.setInterval(self.INTERVAL_MS)
        self.timer.timeout.connect(self.ticked)
        self.last = time.perf_counter()
        self.window_start = self.last
        self.reset()
        self.pending_keys: dict[int, float] = {}
        self.displayed: set[int] = set()
        self.collecting_since = 0.0
        gc.callbacks.append(self.collected)
        application.installEventFilter(self)
        ProbedApplication.probe = self
        install_timed_handles(self)
        self.sampler = StackSampler(threading.get_ident())
        self.timer.start()
        self.sink.write(f"{time.time():.3f} probe started interval_ms={self.INTERVAL_MS} "
                        f"slow_ms={self.SLOW_MS:.0f} events_timed={application is ProbedApplication.active}\n")

    def reset(self) -> None:
        self.ticks = 0
        self.worst_ms = 0.0
        self.late_ms = 0.0
        self.buckets = [0] * len(self.STALL_BUCKETS)
        self.keys: list[float] = []
        self.gc_ms: list[float] = []
        # Each outermost event's deliveries and their time, by event type and receiver class.
        self.costs: dict[tuple, list] = {}
        # Every paint event delivered, at any depth: how many, and their time.
        self.paints = [0, 0.0]
        # The frames shown, by how much of the window the box around their paints covers:
        # each size's frames, their whole time and the time of their paints.
        self.frames = [[0, 0.0, 0.0] for _size in self.FRAME_SIZES]
        # Each asyncio callback's runs and their time, by what it runs (`_handle_runs`).
        self.callbacks: dict[object, list] = {}
        self.frame_box, self.frame_paint_ms, self.frame_window = QRect(), 0.0, 1

    def ticked(self) -> None:
        now = time.perf_counter()
        late = (now - self.last) * 1000.0 - self.INTERVAL_MS
        self.last = now
        self.ticks += 1
        if late > 0:
            self.late_ms += late
            self.worst_ms = max(self.worst_ms, late)
            for index, bound in enumerate(self.STALL_BUCKETS):
                if late >= bound:
                    self.buckets[index] += 1
        if now - self.window_start >= self.REPORT_SECONDS:
            self.report(now)

    def report(self, now: float) -> None:
        span = now - self.window_start
        busy = 100.0 * self.late_ms / (span * 1000.0)
        stalls = " ".join(f">={bound}:{count}" for bound, count in zip(self.STALL_BUCKETS, self.buckets))
        keys = sorted(self.keys)
        key_line = (f"keys={len(keys)} key_p50={keys[len(keys) // 2]:.1f} key_max={keys[-1]:.1f}"
                    if keys else "keys=0")
        pauses = (f"gc={len(self.gc_ms)} gc_max_ms={max(self.gc_ms):.1f} gc_total_ms={sum(self.gc_ms):.0f}"
                  if self.gc_ms else "gc=0")
        self.sink.write(f"{time.time():.3f} span={span:.1f}s ticks={self.ticks} "
                        f"worst_stall_ms={self.worst_ms:.1f} loop_busy={busy:.0f}% {stalls} {key_line} {pauses}\n")
        for line in self.sampler.taken():
            self.sink.write(f"{time.time():.3f} hot {line}\n")
        self.sink.write(f"{time.time():.3f} {self.spent_line()}\n")
        self.sink.write(f"{time.time():.3f} {self.frames_line()}\n")
        self.sink.write(f"{time.time():.3f} {self.loop_line()}\n")
        if self.work is not None:
            self.sink.write(f"{time.time():.3f} {self.work.line()}\n")
            self.work.reset()
        self.window_start = now
        self.reset()

    COSTLIEST = 6
    FRAME_SIZES = ((0.1, "small"), (0.5, "mid"), (2.0, "large"))
    """A frame's size is the share of its window the box around everything it painted covers:
    under a tenth, under half, or more. Qt uploads that box to the GPU to show the frame, so
    two small paints far apart (a tab title, a ribbon at the bottom) make a large frame."""

    def painted(self, widget: QWidget, event: QEvent, took_ms: float) -> None:
        """A widget painted inside the frame being shown."""
        # Qt's own answer: some Toad widgets keep the app in an attribute named `window`.
        window = QWidget.window(widget)
        self.frame_box = self.frame_box.united(QRect(widget.mapTo(window, event.rect().topLeft()), event.rect().size()))
        self.frame_window = max(1, window.width() * window.height())
        self.frame_paint_ms += took_ms

    def frame_shown(self, window: QObject, took_ms: float) -> None:
        """A window's UpdateRequest ended: the frame it painted and showed."""
        if id(window) not in self.displayed and isinstance(window, QWidget):
            self.displayed.add(id(window))
            self.sink.write(f"{time.time():.3f} {self.display_line(window)}\n")
        share = self.frame_box.width() * self.frame_box.height() / self.frame_window
        size = next(index for index, (under, _name) in enumerate(self.FRAME_SIZES) if share < under)
        frames = self.frames[size]
        frames[0] += 1
        frames[1] += took_ms
        frames[2] += self.frame_paint_ms
        self.frame_box, self.frame_paint_ms = QRect(), 0.0

    @staticmethod
    def display_line(window: QWidget) -> str:
        """What a window's frames are drawn into and shown on, written once for each window:
        its pixel ratio, the screen's logical DPI and the window font's size in points and
        its line height in Qt's pixels, the screen's refresh rate and depth, the swap
        interval its surface was asked for and got, the surface's colour sizes, and the backing store Qt paints into (its pixel
        format decides whether showing a frame converts the whole picture first)."""
        handle = window.windowHandle()
        if handle is None:
            return f"display window={type(window).__name__} has no native window"
        screen, asked, got = handle.screen(), handle.requestedFormat(), handle.format()
        store = window.backingStore()
        painted = store.paintDevice() if store is not None else None
        if painted is None:
            pixels = "none"
        else:
            fmt = qimage_format(painted)
            label = fmt.name if fmt is not None else type(painted).__name__
            pixels = f"{label} depth={painted.depth()} {painted.width()}x{painted.height()}"
        effective_hz = toad_platform.host.display_refresh_rate(screen.refreshRate())
        return (f"display window={type(window).__name__} {window.width()}x{window.height()} "
                f"ratio={window.devicePixelRatioF():.3f} logical_dpi={screen.logicalDotsPerInch():.1f} "
                f"font={window.font().pointSizeF():.1f}pt/{QFontMetricsF(window.font()).height():.2f}px "
                f"screen={effective_hz:.0f}Hz(qt={screen.refreshRate():.0f}Hz) "
                f"qt_anim_ms={qt_animation_interval_ms()} depth={screen.depth()} "
                f"surface={handle.surfaceType().name} swap_interval asked={asked.swapInterval()} got={got.swapInterval()} "
                f"rgba={got.redBufferSize()}/{got.greenBufferSize()}/{got.blueBufferSize()}/{got.alphaBufferSize()} "
                f"backing_store={pixels}")

    def frames_line(self) -> str:
        """Each frame size's count, mean time and the mean time left once its paints are
        taken out: what showing a frame of that size cost."""
        return "frames " + " | ".join(
            f"{name} {count}x {took / count:.1f}ms show {(took - painted) / count:.1f}ms" if count else f"{name} 0x"
            for (_under, name), (count, took, painted) in zip(self.FRAME_SIZES, self.frames))

    def spent(self, kind: QEvent.Type, receiver: QObject, took_ms: float) -> None:
        """An outermost event was delivered: its whole time, nested events included."""
        cost = self.costs.get((kind, type(receiver)))
        if cost is None:
            cost = self.costs[kind, type(receiver)] = [0, 0.0]
        cost[0] += 1
        cost[1] += took_ms

    def spent_line(self) -> str:
        """Where the span's time went, by the event Qt delivered: the costliest outermost
        events, each `Type/Receiver deliveries x total ms`, then every paint event's share.
        Qt paints and shows a window inside the UpdateRequest it delivers to it, so that
        row's time less the paints' is what showing the frame cost."""
        costliest = sorted(self.costs.items(), key=lambda cost: -cost[1][1])[:self.COSTLIEST]
        rows = " | ".join(f"{kind.name}/{receiver.__name__} {count}x {took:.0f}ms"
                          for (kind, receiver), (count, took) in costliest)
        return f"spent {rows or '(nothing)'} ; paints {self.paints[0]}x {self.paints[1]:.0f}ms"

    def ran(self, what: object, took_ms: float) -> None:
        """An asyncio callback ran on this thread: a coroutine's step, or a plain callback."""
        cost = self.callbacks.get(what)
        if cost is None:
            cost = self.callbacks[what] = [0, 0.0]
        cost[0] += 1
        cost[1] += took_ms

    @staticmethod
    def named(what: object) -> str:
        """A coroutine's code or a callback's function, by its qualified name."""
        if isinstance(what, types.CodeType):
            return what.co_qualname
        if inspect.isroutine(what):
            return what.__qualname__
        return type(what).__name__

    def loop_line(self) -> str:
        """The span's costliest asyncio work: each coroutine's steps (or plain callback's
        runs) as `name runs x total ms`, and every callback's count and time. qasync runs
        them from Qt timer events, which the `spent` line shows only as `Timer/_SimpleTimer`."""
        costliest = sorted(self.callbacks.items(), key=lambda cost: -cost[1][1])[:self.COSTLIEST]
        rows = " | ".join(f"{self.named(what)} {count}x {took:.0f}ms" for what, (count, took) in costliest)
        runs = sum(count for count, _took in self.callbacks.values())
        total = sum(took for _count, took in self.callbacks.values())
        return f"loop {rows or '(nothing)'} ; callbacks {runs}x {total:.0f}ms"

    def slow(self, took_ms: float, what: str) -> None:
        """Work that held the thread past `SLOW_MS`, named."""
        self.sink.write(f"{time.time():.3f} slow {took_ms:.0f}ms {what}\n")

    def collected(self, phase: str, info: dict) -> None:
        """Python's collector paused the thread it ran on: how long, from its start to stop."""
        if phase == "start":
            self.collecting_since = time.perf_counter()
        elif self.collecting_since:
            took = (time.perf_counter() - self.collecting_since) * 1000.0
            self.gc_ms.append(took)
            self.collecting_since = 0.0
            if took > self.SLOW_MS:
                self.slow(took, f"gc generation={info.get('generation')} collected={info.get('collected')}")

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        kind = event.type()
        # A hardware key arrives as a key press; a phone's soft keyboard as an input-method
        # event (each letter grows the word being composed, and a space commits it).
        if kind in self.INPUT_EVENTS and isinstance(watched, QWidget):
            self.pending_keys.setdefault(id(watched), time.perf_counter())
        elif kind is QEvent.Type.Paint and self.pending_keys:
            # A text edit paints through its viewport, a child of the widget the key reached.
            widget = watched
            while isinstance(widget, QWidget):
                pressed = self.pending_keys.pop(id(widget), None)
                if pressed is not None:
                    self.keys.append((time.perf_counter() - pressed) * 1000.0)
                    break
                widget = widget.parentWidget()
        return False

    @classmethod
    def requested(cls) -> bool:
        return bool(os.environ.get("TOAD_FRAME_PROBE")) or (paths.get_state() / "frame-probe").is_file()

    @classmethod
    def application(cls, arguments: list[str]) -> ToadApplication:
        """The process's QApplication: one that times each event's delivery when the probe is
        asked for, and otherwise catches `QEvent.Quit` directly on `QApplication.event` with
        zero application-wide event filter overhead."""
        return (ProbedApplication if cls.requested() else ToadApplication)(arguments)

    @classmethod
    def start_if_requested(cls, application: QApplication) -> FrameProbe | None:
        if not cls.requested():
            return None
        return cls(application, paths.get_log() / "frame-probe.log")


class ToadApplication(QApplication):
    """Toad's QApplication: intercepts `QEvent.Quit` posted directly to the application so
    the shared asyncio client shutdown runs before qasync exits the loop, without installing
    an application-wide Python `eventFilter` that runs on every timer, paint and scroll event."""

    def __init__(self, arguments: list[str]) -> None:
        super().__init__(arguments)
        self._on_quit = None

    def on_quit(self, callback) -> None:
        self._on_quit = callback

    def event(self, event: QEvent) -> bool:  # type: ignore[override]
        if event.type() == QEvent.Type.Quit and self._on_quit is not None:
            self._on_quit()
            return True
        return super().event(event)


class ProbedApplication(ToadApplication):
    """A QApplication that times each event's whole delivery, so a stall names the event and
    the receiver it was spent in. Made only when the probe is asked for (`FrameProbe.application`)."""

    active: ProbedApplication | None = None
    probe: FrameProbe | None = None
    depth = 0

    def __init__(self, arguments: list[str]) -> None:
        super().__init__(arguments)
        ProbedApplication.active = self

    def notify(self, receiver: QObject, event: QEvent) -> bool:  # type: ignore[override]
        probe = ProbedApplication.probe
        if probe is None:
            return super().notify(receiver, event)
        kind = event.type()
        work = probe.work if kind is QEvent.Type.UpdateRequest and not ProbedApplication.depth else None
        started = time.perf_counter()
        ProbedApplication.depth += 1
        if work is not None:
            work.began(sys._getframe().f_code)
        try:
            return super().notify(receiver, event)
        finally:
            if work is not None:
                work.ended()
            ProbedApplication.depth -= 1
            took = (time.perf_counter() - started) * 1000.0
            if kind is QEvent.Type.Paint:
                probe.paints[0] += 1
                probe.paints[1] += took
                if isinstance(receiver, QWidget):
                    probe.painted(receiver, event, took)
            if not ProbedApplication.depth:
                probe.spent(kind, receiver, took)
                if kind is QEvent.Type.UpdateRequest:
                    probe.frame_shown(receiver, took)
            if took > probe.SLOW_MS:
                name = receiver.objectName() if isinstance(receiver, QObject) else ""
                probe.slow(took, f"event={kind.name} receiver={type(receiver).__name__}"
                                 f"{'#' + name if name else ''} depth={ProbedApplication.depth}")


_timed_handles_installed = False


def install_timed_handles(probe: FrameProbe) -> None:
    """Time every asyncio callback the GUI thread runs, naming slow ones by their task."""
    global _timed_handles_installed
    if _timed_handles_installed:
        return
    _timed_handles_installed = True
    ui_thread = threading.get_ident()
    run = asyncio.Handle._run

    def timed_run(self: asyncio.Handle) -> None:
        # Only time handles on the GUI thread where the probe lives; background
        # asyncio loops (such as the remote observation peer) otherwise pollute
        # `loop` timings and mutate `probe.callbacks` concurrently without a lock.
        if threading.get_ident() != ui_thread:
            run(self)
            return
        started = time.perf_counter()
        try:
            run(self)
        finally:
            took = (time.perf_counter() - started) * 1000.0
            probe.ran(_handle_runs(self), took)
            if took > probe.SLOW_MS:
                probe.slow(took, _describe_handle(self))

    asyncio.Handle._run = timed_run  # type: ignore[method-assign]


def _handle_runs(handle: asyncio.Handle) -> object:
    """What a handle runs, as one thing to count by: a task's step is its coroutine's
    code (every task running the same coroutine function counts together), any other
    callback is its function."""
    callback = handle._callback  # the handle's own record of what it runs
    task = getattr(callback, "__self__", None)
    if isinstance(task, asyncio.Task):
        coro = task.get_coro()
        return coro.cr_code if isinstance(coro, types.CoroutineType) else task
    return getattr(callback, "__func__", callback)


def _describe_handle(handle: asyncio.Handle) -> str:
    callback = handle._callback  # the handle's own record of what it runs
    task = getattr(callback, "__self__", None)
    if isinstance(task, asyncio.Task):
        coroutine = task.get_coro()
        return f"task={task.get_name()} coroutine={getattr(coroutine, '__qualname__', coroutine)}"
    return f"callback={getattr(callback, '__qualname__', repr(callback))}"
