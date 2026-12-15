"""Textual backend for ``formbridge.animation.FlashCoordinator``."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping

from formbridge.animation.flash_coordinator import FlashCoordinator, FlashSurface
from textual.color import Color
from textual.timer import Timer
from textual.widget import Widget
from ui_theme.scheme import PrimaryColour


class TextualFlashSurface(FlashSurface):
    """Drives ``FlashCoordinator`` ticks on a Textual ``Widget`` and paints RGBA overlays."""

    def __init__(
        self,
        host: Widget,
        *,
        coordinator: FlashCoordinator | None = None,
    ) -> None:
        self._host = host
        self._timer: Timer | None = None
        self.coordinator = coordinator if coordinator is not None else FlashCoordinator()
        self._targets: dict[str, object] = {}
        self._painted_keys: set[str] = set()
        self.coordinator.register_surface(self)

    def bind_targets(self, targets: Mapping[str, object]) -> None:
        """Replace the key-to-target map tracked by this surface."""
        removed = self._painted_keys - targets.keys()
        for key in removed:
            target = self._targets.get(key)
            if target is not None:
                self.clear_target_flash(target)
        self._painted_keys.difference_update(removed)
        self._targets = dict(targets)

    def queue_flash(self, keys: Iterable[str]) -> None:
        """Start one synchronized flash cohort for ``keys`` on this surface's coordinator."""
        self.coordinator.queue_flash_batch(keys)

    def visible_recipients(self, keys: Collection[str]) -> set[tuple[int, str]]:
        recipients: set[tuple[int, str]] = set()
        for key in keys:
            target = self._targets.get(key)
            if target is not None and self.target_visible(target):
                recipients.add((id(target), key))
        return recipients

    def on_flash_frame(self, active_rgba: Mapping[str, tuple[int, int, int, int]]) -> None:
        finished = self._painted_keys - active_rgba.keys()
        for key in finished:
            target = self._targets.get(key)
            if target is not None:
                self.clear_target_flash(target)
        self._painted_keys.difference_update(finished)

        for key, rgba in active_rgba.items():
            target = self._targets.get(key)
            if target is None or not self.target_visible(target):
                continue
            self.paint_target_rgba(target, rgba)
            self._painted_keys.add(key)
            self.coordinator.acknowledge_painted((id(target), key), key, rgba[3])

    def dispose(self) -> None:
        """Clear all active tints and detach from the coordinator."""
        for key in tuple(self._painted_keys):
            target = self._targets.get(key)
            if target is not None:
                self.clear_target_flash(target)
        self._painted_keys.clear()
        self.coordinator.unregister_surface(self)
        self._targets.clear()

    def color_for_key(
        self, key: str, default_rgb: tuple[int, int, int]
    ) -> tuple[int, int, int]:
        del key
        # Toad's Textual hosts are all `ThemedApp`s; the flash is their primary colour.
        if self._host.is_mounted:
            rgb = self._host.app.colours.colour(PrimaryColour)
            return (rgb.r, rgb.g, rgb.b)
        return default_rgb

    def schedule_tick(self, interval_ms: int, callback: Callable[[], None]) -> None:
        self.stop_tick()
        if not self._host.is_mounted:
            return
        self._timer = self._host.set_interval(max(0.008, interval_ms / 1000.0), callback)

    def stop_tick(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    @staticmethod
    def _mounted_widget(target: object) -> Widget | None:
        return target if isinstance(target, Widget) and target.is_mounted else None

    def target_visible(self, target: object) -> bool:
        widget = self._mounted_widget(target)
        return widget is not None and bool(widget.display)

    def paint_target_rgba(
        self, target: object, rgba: tuple[int, int, int, int]
    ) -> None:
        widget = self._mounted_widget(target)
        if widget is None:
            return
        red, green, blue, alpha = rgba
        widget.styles.background = Color(red, green, blue, alpha / 255.0)

    def clear_target_flash(self, target: object) -> None:
        widget = self._mounted_widget(target)
        if widget is None:
            return
        widget.styles.background = None
