"""The native sidebar panel contract, below its containers and controls."""

from __future__ import annotations

from textual.message import Message
from textual.widget import Widget


class SidebarPanelWidget(Widget):
    """Every sidebar panel accepts visibility changes; passive panels do nothing."""

    class ConfigurationRefreshRequested(Message):
        """Read the viewed subject's original configuration declarations again."""

    @property
    def panel_identity(self):
        """The nominal widget role identifies a panel across its lazy realizations."""
        return type(self)

    def finish(self) -> None:
        """Passive panels have no pending edit to submit."""

    def sidebar_visibility_changed(self) -> None:
        pass
