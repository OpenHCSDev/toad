"""A mixin that redraws when the app's theme changes."""

from __future__ import annotations

from abc import abstractmethod

from textual import events
from textual.dom import DOMNode
from textual import on


class FollowsTheme(DOMNode):
    """Redraws when the app's theme changes; each member says how in theme_changed."""

    @on(events.Mount)
    def _on_mount(self, event: events.Mount) -> None:
        self.app.theme_changed_signal.subscribe(
            self, lambda _theme: self.theme_changed()
        )

    @abstractmethod
    def theme_changed(self) -> None: ...
