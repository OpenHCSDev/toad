"""One scheduled repaint at the next row-age wording change, shared by native sidebars."""
from __future__ import annotations

import asyncio
import time
from abc import abstractmethod
from collections.abc import Iterable

from toad.sidebar_rows import RowAge


class RowAgeRefresh:
    """Reword retained rows without reading Core, moving rows or polling per row.

    A plain mixin: Qt and Textual's native metaclasses cannot compose abc.ABC.
    """

    _age_refresh: asyncio.TimerHandle | None = None

    @abstractmethod
    def row_ages_visible(self) -> bool: ...

    @abstractmethod
    def row_ages(self) -> Iterable[RowAge]: ...

    @abstractmethod
    def paint_row_ages(self) -> None: ...

    def stop_row_ages(self) -> None:
        if self._age_refresh is not None:
            self._age_refresh.cancel()
            self._age_refresh = None

    def schedule_row_ages(self) -> None:
        self.stop_row_ages()
        if not self.row_ages_visible():
            return
        now = time.time()
        next_change = min((age.changes_at(now) for age in self.row_ages()), default=float('inf'))
        if next_change != float('inf'):
            self._age_refresh = asyncio.get_running_loop().call_later(
                max(0.05, next_change - now + 0.05), self._refresh_row_ages)

    def _refresh_row_ages(self) -> None:
        self._age_refresh = None
        if self.row_ages_visible():
            self.paint_row_ages()
            self.schedule_row_ages()
