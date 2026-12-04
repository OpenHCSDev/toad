"""Toolkit-neutral command palette and checkout "Open in…" launcher shared by Qt and Textual.

Both Qt's ``QtCommandPaletteDialog`` and Textual's ``ApplicationCommands`` inherit
``CommandPaletteView`` and read ``CommandPaletteState.entries(app)`` so actions, channel/thread
jumps, fuzzy ranking, and external checkout launchers behave identically on every frontend.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import dataclass
import inspect
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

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
        from toad.client.application_actions import ApplicationAction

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


def open_checkout_in(kind: str, checkout: Path) -> str:
    """Launch an external terminal, editor, or file manager on ``checkout`` (detached)."""
    target = Path(checkout).expanduser().resolve()
    if not target.exists():
        raise FileNotFoundError(f"Checkout path does not exist: {target}")
    if kind == "files":
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        exe = shutil.which(opener)
        if exe is None:
            raise FileNotFoundError(f"No file manager launcher found ({opener})")
        subprocess.Popen([exe, str(target)], start_new_session=True)
        return f"Opened {target} in file manager"
    if kind == "editor":
        raw = os.environ.get("VISUAL") or os.environ.get("EDITOR") or ""
        argv = shlex.split(raw) if raw.strip() else []
        if not argv:
            for candidate in ("code", "cursor", "zed", "xdg-open"):
                if found := shutil.which(candidate):
                    argv = [found]
                    break
        if not argv:
            raise FileNotFoundError("Set $VISUAL or $EDITOR to open checkouts in an editor.")
        subprocess.Popen([*argv, str(target)], cwd=target, start_new_session=True)
        return f"Opened {target} in {Path(argv[0]).name}"
    if kind == "terminal":
        raw = os.environ.get("TERMINAL") or ""
        candidates = [raw] if raw.strip() else []
        candidates.extend(
            ("ghostty", "kitty", "alacritty", "wezterm", "st", "x-terminal-emulator", "xterm")
        )
        for candidate in candidates:
            parts = shlex.split(candidate)
            if not parts:
                continue
            if found := shutil.which(parts[0]):
                subprocess.Popen([found, *parts[1:]], cwd=target, start_new_session=True)
                return f"Opened terminal in {target}"
        raise FileNotFoundError("No terminal emulator found (set $TERMINAL).")
    raise ValueError(f"Unknown open-in target: {kind!r}")
