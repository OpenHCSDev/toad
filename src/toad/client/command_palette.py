"""Toolkit-neutral command palette shared by Qt and Textual.

Both Qt's ``QtCommandPaletteDialog`` and Textual's ``ApplicationCommands`` inherit
``CommandPaletteView`` and read ``CommandPaletteState.entries(app)`` so actions, channel/thread
jumps, and fuzzy ranking behave identically on every frontend.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import inspect

from toad.client.application_actions import ApplicationAction
from toad.client.fuzzy import FuzzySearch


@dataclass(frozen=True)
class PaletteItem:
    """One selectable row in the command palette (an action or a navigation target)."""

    label: str
    category: str
    description: str
    key_display: str
    run: Callable[[], object]


class CommandPaletteState:
    """Builds and fuzzy-filters the unified list of actions and conversation targets."""

    def __init__(self) -> None:
        self._fuzzy = FuzzySearch()

    @staticmethod
    def entries(app) -> tuple[PaletteItem, ...]:
        items: list[PaletteItem] = []
        for command, label in ApplicationAction.palette(app):
            key_display = next((k for ks in command.keys.values() for k in ks), "")
            items.append(
                PaletteItem(
                    label=label,
                    category="Action",
                    description=command.description(),
                    key_display=key_display,
                    run=lambda cmd=command: cmd.apply(app),
                )
            )
        items.extend(_navigation_items(app))
        return tuple(items)

    def filter(self, query: str, items: Sequence[PaletteItem]) -> tuple[PaletteItem, ...]:
        cleaned = query.strip()
        if not cleaned:
            return tuple(items)
        scored: list[tuple[float, int, PaletteItem]] = []
        for index, item in enumerate(items):
            label_score, _ = self._fuzzy.match(cleaned, item.label)
            haystack = f"{item.category} {item.label} {item.description}"
            full_score, _ = self._fuzzy.match(cleaned, haystack)
            best = max(label_score, full_score * 0.7)
            if best > 0:
                scored.append((best, -index, item))
        scored.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return tuple(item for _, _, item in scored)


def _navigation_items(app) -> list[PaletteItem]:
    """Channel and thread quick-jump entries read from the active coordination snapshot."""
    items: list[PaletteItem] = []
    access = getattr(app, "coordination_access", None)
    if access is None:
        return items
    try:
        current = access.open_current()
    except Exception:
        return items
    if current is None:
        return items
    snapshot = getattr(current, "snapshot", None)
    if snapshot is not None and hasattr(snapshot, "threads"):
        for name in sorted(snapshot.threads.keys()):
            items.append(
                PaletteItem(
                    label=f"@{name}",
                    category="Thread",
                    description=f"Open direct conversation with @{name}",
                    key_display="",
                    run=lambda target=name: app.open_direct_messages(target),
                )
            )
    channels = getattr(current, "channels", None)
    if channels is not None:
        channel_names = (
            sorted(channels.keys())
            if isinstance(channels, dict)
            else sorted(getattr(ch, "name", "") for ch in channels if getattr(ch, "name", ""))
        )
        for ch_name in channel_names:
            items.append(
                PaletteItem(
                    label=ch_name,
                    category="Channel",
                    description=f"Open channel {ch_name}",
                    key_display="",
                    run=lambda target=ch_name: _open_channel(app, target),
                )
            )
    return items


def _open_channel(app, channel_name: str) -> object:
    from toad.navigation_target import ChannelTarget

    nav = app.workspace_sessions.navigation_owner()
    return ChannelTarget(channel_name).open(nav.navigation_context)


def run_palette_item(item: PaletteItem, schedule: Callable[[object], None] | None = None) -> None:
    """Invoke a chosen ``PaletteItem``, scheduling coroutines cleanly when async."""
    outcome = item.run()
    if inspect.isawaitable(outcome):
        if schedule is not None:
            schedule(outcome)
        else:
            asyncio.ensure_future(outcome)


class CommandPaletteView:
    """Shared base inherited by Qt's ``QtCommandPaletteDialog`` and Textual's palette provider."""

    def create_palette_state(self) -> CommandPaletteState:
        return CommandPaletteState()
