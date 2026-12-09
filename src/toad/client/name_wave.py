"""A working thread waves through its own name, for every frontend.

Tristan, 2026-11-08: "replace the spinner with a colour/bold wave through the letters of
the thread or channel name". The effect is `ui_theme.effects.NAME_WAVE`, a `BandSweep` of
the accent crossing the line; its frames come from the app's one `AnimationClock`, so
every waving name on screen shows the same phase. What a line decides (being busy starts
the wave, idling stops it, the name is bold while it runs) and how a band's fractions
become cells of a line are declared here once: Textual's `ViewLabel` and backend, and
Qt's sidebar rows, tabs and row delegate, inherit them.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from ui_theme.effects import TAB_WIPE, Band, Effect

from toad.motion import NAME_WAVE, TAB_MARQUEE, CirculatingBand, MarqueeSweep


class PaintedRowTone:
    """Nominal carrier for a sidebar row's cached alternating background RGBA."""

    _painted_rgba: int = 0


class BandCells:
    """How a `Band` (fractions of a line) covers a line of `width` cells: each edge rounds
    to the nearest cell. Textual's colour backend and Qt's band painters read it here, so a
    band covers the same characters in both."""

    @staticmethod
    def band_cells(band: Band, width: int) -> tuple[int, int]:
        start = max(0, min(width, round(band.start * width)))
        end = max(start, min(width, round(band.end * width)))
        return start, end

    @classmethod
    def band_spans(cls, band: Band, width: int) -> tuple[tuple[int, int], ...]:
        """The cells the name wave's band covers as it goes round the line (`CirculatingSweep`):
        one span, or two while it wraps from the end back to the start. Pieces that cover no
        cell are left out."""
        pieces = CirculatingBand(band.colour, band.start, band.end).pieces()
        return tuple(span for piece in pieces if (span := cls.band_cells(piece, width))[0] < span[1])


class NameWave(BandCells):
    """A line that waves through its name while its thread works. A plain parent: each
    frontend's line says how its effect runs (`wave_running`, `start_wave`, `stop_wave`)
    and paints the frame it reads."""

    name_wave: ClassVar[Effect[Band]] = NAME_WAVE
    painted_span: tuple[tuple[int, int], ...] = ()  # the band's cells as the line last drew them; none before its first frame

    def wave_moved(self, span: tuple[tuple[int, int], ...]) -> bool:
        """Whether a frame's band covers other cells than the line last drew. The band is
        drawn in whole cells, so a frame that leaves it on the same cells would paint the same
        line: on a busy bus about 40% of 660 sidebar row frames a second did (`qt_drive idle`)."""
        moved, self.painted_span = span != self.painted_span, span
        return moved

    def wave_span(self) -> tuple[tuple[int, int], ...]:
        """The band's cells over this line now; none while it does not wave. (Each line
        wrote the idle check itself, three times; a line answers only its cells.)"""
        return self.wave_cells() if self.wave_running() else ()

    def wave_cells(self) -> tuple[tuple[int, int], ...]:
        """The band's cells over this line while its wave runs, or none when it has no place
        to draw them (a line whose tree is gone)."""
        raise NotImplementedError

    def wave_phase(self) -> float:
        """How far round the line the band has gone, 0 to 1; 0 while it does not wave."""
        raise NotImplementedError

    def repaint_wave(self) -> None:
        """Paint the line this name occupies."""
        raise NotImplementedError

    def wave_frame_drawn(self) -> None:
        """One frame of the wave reached this line: it is painted when the band covers
        other cells than it last drew, and not otherwise. Every line that waves answers its
        clock here; a line that painted on each frame (Qt's tab title did, and the whole tab
        bar with it, 20 times a second for as long as a thread worked) redrew pixels that
        had not changed."""
        if self.wave_moved(self.wave_span()):
            self.repaint_wave()

    def wave_running(self) -> bool:
        raise NotImplementedError

    def start_wave(self) -> None:
        raise NotImplementedError

    def stop_wave(self) -> None:
        raise NotImplementedError

    def follow_activity(self, busy: bool) -> None:
        """Being busy is drawn, never spelled: it starts the wave without changing the text."""
        if busy:
            if not self.wave_running():
                self.painted_span = ()  # its first frame draws: the band always covers a cell, and the name turns bold with it
                self.start_wave()
        else:
            self.painted_span = ()
            self.stop_wave()

    def name_bold(self) -> bool:
        """The whole name is bold while the wave runs."""
        return self.wave_running()

    def present(self, *args, **kwargs):
        """Present fresh source state into this waving line."""
        raise NotImplementedError


class TitleMarquee(ABC):
    """Shared banner-scroll state for overflowing tab titles. Runs on the frontend's
    `AnimationClock` only while at least one title exceeds its visible rect."""

    marquee_effect: ClassVar[MarqueeSweep] = TAB_MARQUEE

    @abstractmethod
    def marquee_running(self) -> bool: ...

    @abstractmethod
    def start_marquee(self) -> None: ...

    @abstractmethod
    def stop_marquee(self) -> None: ...

    @abstractmethod
    def marquee_elapsed(self) -> float: ...

    def follow_overflow(self, overflowing: bool) -> None:
        if overflowing:
            if not self.marquee_running():
                self.start_marquee()
        elif self.marquee_running():
            self.stop_marquee()


class TabWipe(ABC):
    """Shared chosen-tab underline wipe state driven by `ui_theme.effects.TAB_WIPE`."""

    wipe_effect: ClassVar[Effect[Band]] = TAB_WIPE

    @abstractmethod
    def start_wipe(self, index: int) -> None: ...

    @abstractmethod
    def stop_wipe(self) -> None: ...

    @abstractmethod
    def active_band(self, index: int) -> Band | None: ...

