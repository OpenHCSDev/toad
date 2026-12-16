"""The native sidebar panel contract, below its containers and controls."""

from __future__ import annotations

import asyncio

from textual import on
from textual.containers import Vertical
from textual.events import Unmount
from textual.message import Message
from textual.widget import Widget


class PreservesSidebarReader:
    """Contract for a sidebar widget/viewport that preserves reader scroll position across layout changes."""

    def preserve_reader(self, placements):
        raise NotImplementedError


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


class VerticalSidebarPanel(SidebarPanelWidget, Vertical):
    """A vertical sidebar panel container."""


class AsyncPreviewPanel(Vertical):
    """Vertical preview widget whose readiness event resolves on unmount."""

    _ready: asyncio.Event

    @on(Unmount)
    def on_unmount(self) -> None:
        self._ready.set()

    async def wait_ready(self) -> None:
        await self._ready.wait()
