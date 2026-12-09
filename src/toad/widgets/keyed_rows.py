"""The shared keyed reconciliation over a Textual container's member widgets."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import ClassVar

from textual.widget import Widget

from toad.keyed_rows import KeyedRows


class WidgetKeyedRows[KeyT](KeyedRows[KeyT]):
    """Rows are the member container's child widgets."""

    _member_container: Widget | None = None

    @property
    def member_container(self) -> Widget:
        return self if self._member_container is None else self._member_container

    @member_container.setter
    def member_container(self, container: Widget) -> None:
        self._member_container = container

    def present(self, *args, **kwargs) -> None:
        """Present fresh source state into these keyed rows."""
        raise NotImplementedError

    def member_order(self) -> Iterable[Widget]:
        return self.member_container.children

    def row_attached(self, row: Widget) -> bool:
        return row.is_attached

    def mount_rows(self, rows: Iterable[Widget]) -> None:
        self.member_container.mount_all(rows)

    def order_rows(self, position: Callable[[object], int]) -> None:
        self.member_container.sort_children(key=position)

    def retire_row(self, row: Widget) -> None:
        row.remove()


class QueriedWidgetKeyedRows[KeyT, RowT: Widget](WidgetKeyedRows[KeyT]):
    """Widget rows discovered directly from ``member_container`` by row widget class."""

    row_type: ClassVar[type[Widget]]

    def row_key(self, row: RowT) -> KeyT:
        """The reconciliation key carried by one mounted row widget."""
        raise NotImplementedError

    @property
    def rows(self) -> dict[KeyT, RowT]:
        return {
            self.row_key(row): row
            for row in self.member_container.query_children(self.row_type)
        }


class PlacedWidgetKeyedRows[KeyT](WidgetKeyedRows[KeyT]):
    """Keyed widget rows whose items know their own slot index via `row.place(index)`."""

    def place_row(self, row: Widget, index: int) -> None:
        row.place(index)
