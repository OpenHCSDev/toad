from __future__ import annotations

from collections.abc import Iterable, Iterator

from PySide6.QtWidgets import QTreeWidgetItem
from toad.keyed_rows import KeyedRows


class TreeItemRows[KeyT](KeyedRows[KeyT]):
    """The shared `KeyedRows` reconciliation over one tree item's children. Qt forgets an
    item's open groups when the item is taken out of the tree, so a reorder reopens them
    where they land."""

    parent: QTreeWidgetItem

    def member_order(self) -> Iterator[QTreeWidgetItem]:
        return (self.parent.child(index) for index in range(self.parent.childCount()))

    def row_attached(self, row: QTreeWidgetItem) -> bool:
        return row.parent() is self.parent or (row.parent() is None and row.treeWidget() is not None
                                               and self.parent is row.treeWidget().invisibleRootItem())

    def mount_rows(self, rows: Iterable[QTreeWidgetItem]) -> None:
        """Register the selected native children, then publish each line's placement."""
        rows = tuple(rows)
        self.parent.addChildren(rows)
        for row in rows:
            row.placed()

    def reconcile_keys(self, wanted: Iterable[KeyT], *, changed: frozenset[KeyT] = frozenset()) -> None:
        tree = self.parent.treeWidget()
        if tree is None:
            super().reconcile_keys(wanted, changed=changed)
            return
        with tree.batching_row_tones():
            super().reconcile_keys(wanted, changed=changed)

    def order_rows(self, position) -> None:
        """Move only the lines out of place, each where it belongs, reopening its groups."""
        tree = self.parent.treeWidget()
        if tree is None:
            self._order_rows_immediate(position)
            return
        with tree.batching_row_tones(), tree.restoring_expansion():
            self._order_rows_immediate(position)

    def _order_rows_immediate(self, position) -> None:
        ordered = sorted(self.member_order(), key=position)
        out_of_place = sum(1 for index, row in enumerate(ordered) if self.parent.child(index) is not row)
        if not out_of_place:
            return
        # Replace children in one bulk takeChildren/addChildren pair (2 signals) instead of N
        # individual takeChild/insertChild pairs (2N signals that each clear the delegate cache).
        if out_of_place > 1:
            states = [(group, group.isExpanded(), group.isSelected()) for row in ordered for group in row.subtree()]
            self.parent.takeChildren()
            self.parent.addChildren(ordered)
            for group, opened, selected in states:
                group.setExpanded(opened)
                group.setSelected(selected)
            return
        for index, row in enumerate(ordered):
            if self.parent.child(index) is not row:
                states = [(group, group.isExpanded(), group.isSelected()) for group in row.subtree()]
                self.parent.takeChild(self.parent.indexOfChild(row))
                self.parent.insertChild(index, row)
                for group, opened, selected in states:
                    group.setExpanded(opened)
                    group.setSelected(selected)

    def retire_row(self, row: QTreeWidgetItem) -> None:
        for line in row.subtree():
            line.retired()
        self.parent.removeChild(row)
