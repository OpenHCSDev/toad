"""Each frame tracks terminal flush completion, readiness and deferred source work."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, replace
from functools import partial
from typing import ClassVar
from weakref import ref

from metaclass_registry.declared_family import DeclaredFamily
from textual._paint_state import PaintState
from textual.geometry import Region
from textual.app import ScreenStackError, UnknownModeError
from textual import events
from textual.strip import Strip
from textual.widget import Widget
from ui_theme.clock import Animation, AnimationTarget
from ui_theme.effects import Effect, Fade, Frame, Mix, TextFade
from ui_theme.scheme import BackgroundColour, ThemeColour

from toad.tone_paint import TonePaint
from textual import on


class FrameState(DeclaredFamily, affix="Frame"):
    ready = False

    @property
    def scene(self):
        return self

    def displayed(self, frame):
        """Presented, suspended and closed frames have nothing further to flush."""

    def defer[Result](self, frame: FramePresentation, owner: Widget, callback: Callable[[], Result]):
        frame.callbacks[owner, callback] = None
        owner.call_after_refresh(frame.flush_owner, owner, callback)

    def begin(self, frame: FramePresentation):
        frame.state = PendingFrame()
        frame.presented.clear()

    def suspend(self, frame: FramePresentation):
        frame.state = SuspendedFrame(self)

    def resume(self, frame: FramePresentation):
        pass

    def restore(self, frame: FramePresentation):
        self.begin(frame)
        frame.screen.refresh()


class DisplayingFrame(FrameState, declared_name=None):
    """A frame state waiting on its terminal flush."""

    def displayed(self, frame):
        writing = WritingFrame(self.scene)
        frame.state = writing
        frame.screen.app._driver.call_after_flush(partial(frame.written, writing))


class PendingFrame(DisplayingFrame):
    pass


class SceneFrame(FrameState, declared_name=None):
    """A frame state bound to the pending scene it is writing or presenting."""

    def __init__(self, scene: PendingFrame):
        self._scene = scene

    @property
    def scene(self):
        return self._scene


class WritingFrame(DisplayingFrame, SceneFrame):
    pass


class InactiveFrame(FrameState, declared_name=None):
    """A frame state that is no longer active to suspend."""

    def suspend(self, frame: FramePresentation):
        pass


class SuspendedFrame(InactiveFrame):
    def __init__(self, previous: FrameState):
        self.previous = previous

    @property
    def scene(self):
        return self.previous.scene

    def resume(self, frame: FramePresentation):
        self.previous.restore(frame)


class PresentedFrame(SceneFrame):
    ready = True

    def restore(self, frame: FramePresentation):
        frame.present()


class ClosedFrame(InactiveFrame):
    def defer[Result](self, frame: FramePresentation, owner: Widget, callback: Callable[[], Result]):
        pass

    def begin(self, frame: FramePresentation):
        pass


class FramePresentation:
    def __init__(self, screen):
        self._screen = ref(screen)
        self.state: FrameState = PendingFrame()
        self.callbacks: dict[tuple[Widget, Callable[[], object]], None] = {}
        self.presented = asyncio.Event()

    @property
    def screen(self):
        screen = self._screen()
        if screen is None:
            raise ReferenceError("Frame screen has retired")
        return screen

    @property
    def ready(self) -> bool:
        return self.state.ready

    def begin(self):
        self.state.begin(self)

    def awaits_publication(self, owner: Widget, callback: Callable[[], object]) -> bool:
        """Whether this owner's callback already waits for its frame to be written."""
        return (owner, callback) in self.callbacks

    def defer(self, owner: Widget, callback: Callable[[], object]) -> None:
        if not self.awaits_publication(owner, callback):
            self.state.defer(self, owner, callback)

    def flush_owner(self, owner: Widget, callback: Callable[[], object]) -> None:
        """Wait for the sender's frame before waiting for the terminal writer."""
        if self.awaits_publication(owner, callback):
            self.screen.app._driver.call_after_flush(partial(self.release, owner, callback, self.state.scene))

    def release(self, owner: Widget, callback: Callable[[], object], scene: PendingFrame) -> None:
        """Release the admitted owner after its publication's writer join."""
        key = owner, callback
        if key not in self.callbacks:
            return
        if owner.is_attached:
            if scene is not self.state.scene:
                owner.call_after_refresh(self.flush_owner, owner, callback)
                return
            if not self.screen.release_frame_callback(owner, callback):
                return
        del self.callbacks[key]

    def displayed(self):
        self.state.displayed(self)

    def written(self, writing: WritingFrame) -> None:
        if writing is not self.state:
            return
        self.present()

    def present(self) -> None:
        """A written or restored scene releases its same deferred source work."""
        self.state = PresentedFrame(self.state.scene)
        self.presented.set()
        for owner, callback in tuple(self.callbacks):
            if owner.is_attached:
                owner.call_after_refresh(self.flush_owner, owner, callback)

    def suspend(self):
        self.state.suspend(self)
        self.presented.set()

    def resume(self):
        self.state.resume(self)

    def close(self):
        self.state = ClosedFrame()
        self.callbacks.clear()
        self.presented.set()

    async def wait(self) -> bool:
        await self.presented.wait()
        screen = self.screen
        return self.ready and screen.is_attached and screen.is_current


class EffectPhase:
    """Where an effect is: running, not yet started or finished. Only a running one moves."""

    # Whether the effect is moving now.
    in_motion: ClassVar[bool] = False

    def shown[Shown: Frame](self, effect: Effect[Shown], owner: AnimationTarget,
                            position: float = 0.0) -> Shown:
        return effect.final

    def now(self) -> EffectPhase:
        return self

    def stop(self) -> None:
        """Nothing runs, so nothing stops."""

    def paint(self, owner: AnimationEffects[Mix], effect: Effect[Mix], strip: Strip,
              position: float = 0.0):
        """One row of `owner`, at its place through what the effect plays across: the frame
        comes from the phase, so a finished, invisible or row-after-row effect all answer
        in one body (`shown`)."""
        return owner.paint_effects(strip, owner.effect_frame(effect, position))


@dataclass(frozen=True)
class EffectRunning(EffectPhase):
    animation: Animation
    in_motion = True

    def shown[Shown: Frame](self, effect: Effect[Shown], owner: AnimationTarget,
                            position: float = 0.0) -> Shown:
        # The clock ticks only animation-visible targets, but an unfocused app or a
        # covered screen still paints them: a frame frozen at the effect's start would
        # leave a rising row blank and its fade at the background colour.
        # Through the animation, which owns the phase time a continuous effect reads from
        # the clock: the effect alone cannot answer for one.
        return self.animation.at(position) if owner.animation_visible else effect.final

    def now(self) -> EffectPhase:
        return EFFECT_FINISHED if self.animation.finished else self

    def stop(self) -> None:
        self.animation.stop()


class EffectUnstarted(EffectPhase):
    def paint(self, owner: AnimationEffects[Mix], effect: Effect[Mix], strip: Strip,
              position: float = 0.0):
        owner.run_effect(effect)
        return super().paint(owner, effect, strip, position)


class EffectFinished(EffectPhase):
    pass


EFFECT_UNSTARTED, EFFECT_FINISHED = EffectUnstarted(), EffectFinished()


class RowRun:
    """Something drawn as a run of rows, which a cascade plays across.

    One declaration of where a row stands in its run, and one of how many rows it has:
    the height the last layout gave it. Counting from the content instead (summing its
    prepared rows) measures during paint and scroll, which stalls layout: a live block of
    128 paragraphs never settled its height
    (tests/textual/test_transcript_presentation_fencing.py).
    """

    drawn_rows: int = 0
    """How many rows the last layout gave this run."""

    @on(events.Resize)
    def on_resize(self, event: events.Resize) -> None:
        self.drawn_rows = event.size.height

    def row_position(self, y: int) -> float:
        """How far row `y` is through the run: 0 the first row, 1 the last."""
        rows = self.drawn_rows
        return y / (rows - 1) if rows > 1 else 0.0


class AnimationEffects[FrameT: Frame](TonePaint):
    """A native widget whose effect uses the app clock and published visibility."""

    text_fades: ClassVar[tuple[TextFade, ...]] = ()

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.effects: dict[Effect, EffectRunning] = {}
        self.wanted: set[Effect] = set()

    def run_effect(self, effect: Effect) -> None:
        # An effect requested before the widget shows (on mount) starts when it does.
        self.stop_effect(effect)
        self.wanted.add(effect)
        if self.is_on_screen:
            self.start_wanted()

    def start_wanted(self) -> None:
        # A finite effect plays once; a continuous one resumes each time the widget shows.
        for effect in tuple(self.wanted):
            if effect not in self.effects:
                self.effects[effect] = EffectRunning(self.app.colours.clock.start(effect, self))
                if effect.finite:
                    self.wanted.discard(effect)

    def stop_effect(self, *effects: Effect) -> None:
        if effects:
            self.wanted.difference_update(effects)
        else:
            self.wanted.clear()
        for effect in effects or tuple(self.effects):
            self.effects.pop(effect, EFFECT_UNSTARTED).stop()

    def effect_frame[Shown: Frame](self, effect: Effect[Shown], position: float = 0.0) -> Shown:
        return self.effect_phase(effect).shown(effect, self, position)

    def effect_phase(self, effect: Effect[FrameT]) -> EffectPhase:
        return self.effects.get(effect, EFFECT_UNSTARTED).now()

    def effect_in_motion(self, effect: Effect[FrameT]) -> bool:
        """Whether ``effect`` is currently running on this widget."""
        return self.effect_phase(effect).in_motion

    @on(events.Unmount)
    async def on_unmount(self) -> None:
        self.stop_effect()

    @on(events.Hide)
    def on_hide(self) -> None:
        for effect in tuple(self.effects):
            self.effects.pop(effect).stop()
        self.repaint()

    @on(events.Show)
    def on_show(self) -> None:
        self.start_wanted()
        self.repaint()

    def paint_effects(self, strip: Strip, *frames: Mix, position: float = 0.0) -> Strip:
        # Background-origin text rises from the widget's tone; accent flashes
        # keep their declared origin. Both finish at each run's own ink.
        # `position` is the row being drawn: an effect that plays row after row uses it,
        # and one that treats its rows alike ignores it (Effect.at).
        for frame in (
            *frames,
            *(
                (
                    replace(self.effect_frame(effect, position), start=self.text_background)
                    if effect.start is BackgroundColour
                    else self.effect_frame(effect, position)
                )
                for effect in self.text_fades
            ),
        ):
            strip = self.app.colours.paint_rising(frame, strip)
        return strip

    @property
    def animation_visible(self) -> bool:
        if not self.is_attached or not self.app.app_focus:
            return False
        screen = self.screen
        try:
            current = self.app.screen
        except ScreenStackError, UnknownModeError:
            return False
        return screen is current and self in screen._compositor.visible_widgets

    def repaint(self) -> None:
        """What the clock calls on each frame of this widget's effects."""
        self.redraw()

    def redraw(self) -> None:
        """A frame paints over the lines (paint_effects in render_line); the content they
        show is unchanged, so it is not rendered again. Invalidate only the lines the
        running effects actually paint; a one-row throbber or a two-row sidebar name
        should not flush the styles cache of a 200-line conversation widget."""
        if not self.effects:
            return
        region = self._effect_region()
        if region is not None:
            self._invalidate_lines(region)
            self._repaint_required = True
        else:
            self.repaint_lines()

    def _effect_region(self) -> Region | None:
        """The region the running effects paint, or None for the whole widget."""
        return None


class EffectInContent:
    """A widget whose content itself reads the effect frame (in render or its strips), so each
    frame renders the content again instead of repainting the same lines."""

    def redraw(self) -> None:
        self.refresh()


class Animated[FrameT: Frame](AnimationEffects[FrameT], Widget, RowRun):
    """A widget whose own rendered rows receive its declared text fades.

    `RowRun` sits after `Widget` because the row widgets it shares that contract with
    reach it behind their own message pump (`LinkedRows`): one order for both, or a
    class that is both has no linearization.
    """

    # The row count comes from the layout that set it (RowRun.on_resize), never from a
    # measurement taken while painting: reading self.size in render_line stalls a scrolling
    # container's paging (test_channel_scrolling's held paging stopped moving).

    def line_effect(self, y: int) -> Effect | None:
        """Optional single effect painted over line ``y`` after text fades."""
        return None

    def decorate_line(self, strip: Strip, y: int) -> Strip:
        """Optional final per-line styling after effects have painted."""
        return strip

    def render_line(self, y: int, paint: PaintState) -> Strip:
        strip = self.paint_effects(super().render_line(y, paint), position=self.row_position(y))
        if (effect := self.line_effect(y)) is not None:
            start, end = self.effect_span(strip, y)
            strip = Strip.join((strip.crop(0, start),
                                self.effect_frame(effect).paint(self.app.colours, strip.crop(start, end)),
                                strip.crop(end, strip.cell_length)))
        return self.decorate_line(strip, y)

    def effect_span(self, line: Strip, y: int) -> tuple[int, int]:
        """The cells of line `y` its line effect plays over: the whole line."""
        return 0, line.cell_length


class AnimatedContent[FrameT: Frame](EffectInContent, Animated[FrameT]):
    """An animated widget whose content renders the effect frame directly on refresh."""
