"""Shared tab-switch name overlay: the chosen tab's name centred over its messages, fading
in and out on the frontend's shared `AnimationClock`.

Both Textual (`toad.widgets.switch_toast.SwitchToast`) and Qt (`toad.qt.switch_toast.QtSwitchToast`)
inherit `TabSwitchToast` so the swell timing, colours, ready-wait lifecycle, and cancellation on
rapid tab switches live in one toolkit-neutral owner.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass
from typing import ClassVar

from ui_theme.effects import Amount, Motion
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    ForegroundColour,
    HeaderToneColour,
    ThemeColour,
)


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

    title: str = ""

    @property
    def toast_views(self) -> Mapping[str, object]:
        """Workspace session views keyed by mode name."""
        return self.app.workspace_sessions.views

    @abstractmethod
    def toast_view_shown(self, view: object) -> bool:
        """Whether `view` is still the selected, on-screen workspace view."""

    def toast_title(self, mode_name: str) -> str | None:
        """Display title for `mode_name`, or None if no tab owns it."""
        for tab in self.app.open_tabs:
            if tab.mode_name == mode_name:
                return tab.title
        return None

    @abstractmethod
    def schedule_toast_wait(self, coroutine: Coroutine[object, object, None]) -> None:
        """Run `coroutine` exclusively, cancelling any prior pending switch-toast wait."""

    @abstractmethod
    def show_toast_for(self, view: object, title: str) -> None:
        """Position and start the swell animation for `title` over `view`."""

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
        """Wait for `view`'s content to settle, then show its title if it is still selected."""
        await view.wait_content_ready()
        if not self.toast_view_shown(view):
            return
        title = self.toast_title(mode_name)
        if title:
            self.show_toast_for(view, title)
