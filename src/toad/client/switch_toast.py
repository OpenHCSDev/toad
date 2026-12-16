"""Shared tab-switch name overlay: the chosen tab's name centred over its messages, fading
in and out on the frontend's shared `AnimationClock`.

Both Textual (`toad.widgets.switch_toast.SwitchToast`) and Qt (`toad.qt.switch_toast.QtSwitchToast`)
inherit `TabSwitchToast` so the swell timing, colours, ready-wait lifecycle, and cancellation on
rapid tab switches live in one toolkit-neutral owner.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from typing import ClassVar

from ui_theme.effects import Amount, Motion
from toad.geometry import Region
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    ForegroundColour,
    HeaderToneColour,
    MutedColour,
    RuleColour,
    ThemeColour,
)


class ToastRunRole:
    """Visual role of one text run inside the tab-switch overlay."""

    colour: ClassVar[type[ThemeColour]]
    bold: ClassVar[bool] = False
    font_scale: ClassVar[float] = 1.0


class CurrentToastRun(ToastRunRole):
    """The active tab name: bold, larger, full foreground."""

    colour = ForegroundColour
    bold = True
    font_scale = 1.45


class NeighborToastRun(ToastRunRole):
    """Adjacent past/future tab name and beyond-count: slightly smaller and greyer."""

    colour = MutedColour
    bold = False
    font_scale = 0.92


class SeparatorToastRun(ToastRunRole):
    """Directional separator between an adjacent history stop and the active tab."""

    colour = RuleColour
    bold = False
    font_scale = 0.92


@dataclass(frozen=True, slots=True)
class ToastLabel:
    """One toast text entry whose fixed prefix/suffix count badges survive title elision."""

    title: str
    prefix: str = ""
    suffix: str = ""

    @property
    def full_text(self) -> str:
        return f"{self.prefix}{self.title}{self.suffix}"

    def fit(
        self,
        budget: int,
        measure: Callable[[str], int],
        elide: Callable[[str, int], str],
    ) -> str:
        """Fit inside `budget`, eliding only `title` so count badges stay intact."""
        full = self.full_text
        if measure(full) <= budget:
            return full
        badge_w = measure(self.prefix) + measure(self.suffix)
        title_budget = budget - badge_w
        if title_budget > 0:
            fitted_title = elide(self.title, title_budget)
            if fitted_title:
                return f"{self.prefix}{fitted_title}{self.suffix}"
            return f"{self.prefix}{self.suffix}".strip()
        return elide(full, budget)


class ToastSide:
    """One neighbor side (past or future) of a tab-switch card."""

    def past_text(self) -> str:
        return ""

    def future_text(self) -> str:
        return ""

    def past_entry(self) -> tuple[ToastLabel, ...]:
        """Zero or one past-side label, contributed polymorphically with no presence flag."""
        return ()

    def future_entry(self) -> tuple[ToastLabel, ...]:
        """Zero or one future-side label, contributed polymorphically with no presence flag."""
        return ()


class NoToastNeighbor(ToastSide):
    """No visit-history neighbor on this side."""


@dataclass(frozen=True, slots=True)
class ToastNeighbor(ToastSide):
    """Adjacent visit-history tab plus count of additional stops beyond it."""

    title: str
    beyond: int = 0

    def past_label(self) -> ToastLabel:
        """Past side (left / top): count before the previous tab, then its name."""
        return ToastLabel(self.title, prefix=f"+{self.beyond} " if self.beyond else "")

    def future_label(self) -> ToastLabel:
        """Future side (right / bottom): next tab's name, then count after it."""
        return ToastLabel(self.title, suffix=f" +{self.beyond}" if self.beyond else "")

    def past_text(self) -> str:
        return self.past_label().full_text

    def future_text(self) -> str:
        return self.future_label().full_text

    def past_entry(self) -> tuple[ToastLabel, ...]:
        return (self.past_label(),)

    def future_entry(self) -> tuple[ToastLabel, ...]:
        return (self.future_label(),)


@dataclass(frozen=True, slots=True)
class ToastRun:
    """One styled text span inside a row of the tab-switch overlay."""

    text: str
    role: type[ToastRunRole]


@dataclass(frozen=True, slots=True)
class PlacedToastRun(Region):
    """One measured and positioned text run inside a pixel-coordinate card."""

    label: ToastLabel = ToastLabel("")
    role: type[ToastRunRole] = CurrentToastRun


@dataclass(frozen=True, slots=True)
class SwitchToastCard:
    """What the tab-switch overlay displays: current tab flanked by past and future history."""

    current: str
    past: ToastSide = NoToastNeighbor()
    future: ToastSide = NoToastNeighbor()

    @property
    def has_neighbors(self) -> bool:
        return bool(self.past.past_entry() or self.future.future_entry())


@dataclass(frozen=True)
class Swell(Motion[Amount]):
    """Rises to full, holds, then falls back to nothing; it ends at nothing.

    Inheriting `Motion` lets the overlay run at the display's full refresh rate (120 Hz on
    Pixel 8a, 60 Hz on desktop, 30 Hz on TUI) instead of a fixed low frame rate."""

    rise: float
    hold: float
    fall: float

    @property
    def duration(self) -> float:  # type: ignore[override]
        return self.rise + self.hold + self.fall

    def frame(self, elapsed: float) -> Amount:
        rising = self.ease_out(self.progress(elapsed, self.rise))
        falling = self.ease_out(self.progress(self.duration - elapsed, self.fall))
        return Amount(min(rising, falling))

    @property
    def final(self) -> Amount:
        return Amount(0.0)


TAB_TOAST = Swell(rise=0.12, hold=0.5, fall=0.35)


class TabSwitchToast:
    """Shared UX owner of the tab-switch name overlay across Textual and Qt.

    A plain mixin (no `ABC` metaclass) so both Textual's DOMNode metaclass and Qt's shiboken
    metaclass inherit it cleanly without metaclass conflict."""

    toast_effect: ClassVar[Swell] = TAB_TOAST
    background_colour: ClassVar[type[ThemeColour]] = BackgroundColour
    surface_colour: ClassVar[type[ThemeColour]] = HeaderToneColour
    border_colour: ClassVar[type[ThemeColour]] = AccentColour
    foreground_colour: ClassVar[type[ThemeColour]] = ForegroundColour

    card: SwitchToastCard | None = None

    @property
    def title(self) -> str:
        return self.card.current if self.card is not None else ""

    @property
    def toast_views(self) -> Mapping[str, object]:
        """Workspace session views keyed by mode name."""
        return self.app.workspace_sessions.views

    def toast_layout(self):
        """Current declared horizontal/vertical layout family from user UI settings."""
        return self.app.settings.ui.switch_toast_layout

    @abstractmethod
    def toast_view_shown(self, view: object) -> bool:
        """Whether `view` is still the selected, on-screen workspace view."""

    def toast_card(self, mode_name: str) -> SwitchToastCard | None:
        """Current tab title plus its immediate past and future visit-history neighbors."""
        titles = {tab.mode_name: tab.title for tab in self.app.open_tabs}
        current = titles.get(mode_name)
        if not current:
            return None
        position = self.app.tab_order.history_position(mode_name)
        prev_hit = position.previous_in(titles)
        next_hit = position.next_in(titles)
        past: ToastSide = ToastNeighbor(*prev_hit) if prev_hit is not None else NoToastNeighbor()
        future: ToastSide = ToastNeighbor(*next_hit) if next_hit is not None else NoToastNeighbor()
        return SwitchToastCard(current=current, past=past, future=future)

    @abstractmethod
    def schedule_toast_wait(self, coroutine: Coroutine[object, object, None]) -> None:
        """Run `coroutine` exclusively, cancelling any prior pending switch-toast wait."""

    @abstractmethod
    def show_toast_for(self, view: object, card: SwitchToastCard) -> None:
        """Position and start the swell animation for `card` over `view`."""

    @abstractmethod
    def retire(self) -> None:
        """Stop any running toast and hide it immediately."""

    def handle_session_selected(self, mode_name: str) -> None:
        """Retire any toast over the departing view and wait for the chosen view's content."""
        self.retire()
        views = self.toast_views
        if mode_name in views:
            self.schedule_toast_wait(self.present_when_ready(views[mode_name], mode_name))

    async def present_when_ready(self, view: object, mode_name: str) -> None:
        """Wait for `view`'s content to settle, then show its card if it is still selected."""
        await view.wait_content_ready()
        if not self.toast_view_shown(view):
            return
        card = self.toast_card(mode_name)
        if card is not None:
            self.card = card
            self.show_toast_for(view, card)
