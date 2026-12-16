from __future__ import annotations

from functools import cached_property
from pathlib import Path
from typing import Self


class WireScoped:
    """Contract for an object scoped to a coordination wire root."""

    def belongs_to_wire(self, root: Path) -> bool:
        """Unbound objects follow whichever wire is selected; bound scopes override."""
        return True


class BoundBusIdentity(WireScoped):
    """A bound subject owns its bus root and refreshes its reader on that bus."""

    def bound_owner(self) -> Self:
        return self

    async def refresh_panel(self, panel, **kwargs) -> None:
        await panel._refresh_owner(self, **kwargs)

    def wire_root(self) -> str:
        return self.root

    def belongs_to_wire(self, root: Path) -> bool:
        return self.root_path == root

    @cached_property
    def root_path(self) -> Path:
        """The bound wire's root as the observer names it, resolved once per identity: the
        sidebar asks for it on every row of every paint."""
        return Path(self.root).expanduser().resolve()
