"""Qt fuzzy command palette dialog over the shared ``CommandPaletteView`` / ``CommandPaletteState``."""

from __future__ import annotations

import asyncio
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel,
    QLineEdit,
    QListWidget,
    QWidget,
)

from toad.client.command_palette import (
    CommandPaletteView,
    PaletteItem,
    run_palette_item,
)
from toad.qt.metrics import UiGap
from toad.qt.presented_window import PresentedWindow
from toad.qt.qt_types import as_qwidget, populate_list_widget, vbox


class QtCommandPaletteDialog(PresentedWindow, CommandPaletteView):
    """Searchable fuzzy command palette (actions + quick thread/channel jumps) for Qt."""

    _ITEM_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, app, parent: QWidget | None = None) -> None:
        qt_parent = parent if parent is not None else as_qwidget(app)
        super().__init__(qt_parent)
        self._app = app
        self._state = self.create_palette_state()
        self._all_items: tuple[PaletteItem, ...] = self._state.entries(app)
        self.setWindowTitle("Command palette")
        self.resize(560, 440)

        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)

        self.search_input = QLineEdit(self)
        self.search_input.setObjectName("toad-filter-input")
        self.search_input.setPlaceholderText("Type a command, @thread, or #channel…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._refilter)
        self.search_input.returnPressed.connect(self._activate_current)
        self.search_input.installEventFilter(self)
        layout.addWidget(self.search_input)

        self.results = QListWidget(self)
        self.results.setObjectName("toad-filter-list")
        self.results.itemActivated.connect(lambda _item: self._activate_current())
        layout.addWidget(self.results, 1)

        self.hint_label = QLabel("↑↓ navigate · Enter run · Esc close", self)
        self.hint_label.setObjectName("toad-filter-footer")
        layout.addWidget(self.hint_label)

        self._refilter("")
        self.search_input.setFocus()

    def _refilter(self, query: str) -> None:
        matched = self._state.filter(query, self._all_items)
        populate_list_widget(
            self.results,
            (
                (
                    f"{f'[{entry.category}] ' if entry.category != 'Action' else ''}"
                    f"{entry.label}"
                    f"{f'   ({entry.key_display})' if entry.key_display else ''}",
                    entry,
                    entry.description,
                )
                for entry in matched
            ),
            role=int(self._ITEM_ROLE),
        )

    def _activate_current(self) -> None:
        current = self.results.currentItem()
        if current is None:
            return
        entry: PaletteItem = current.data(self._ITEM_ROLE)
        self.accept()
        run_palette_item(entry, schedule=asyncio.ensure_future)

    def filter_list_controls(self) -> tuple[QWidget, QListWidget]:
        return (self.search_input, self.results)
