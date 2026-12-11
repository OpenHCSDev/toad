from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PanelSpec:
    title: str
    flex: bool = False
    collapsed: bool = False
    id: str | None = None
