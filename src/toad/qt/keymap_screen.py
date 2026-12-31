"""Qt's keymap browser: the shared `KeymapBrowsing` flow drawn in Qt.

Opened by `QtToadApp.open_keymap_browser`. The words, the filter, what a selected cell
fills in, Apply/Reset and how a result shows are inherited from the flow Textual's
`KeymapScreen` inherits; this module adds only Qt widgets and their reads and writes.
"""

from __future__ import annotations


from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QTableWidget,
    QTableWidgetItem,
)
from toad.client.application import ClientApplication
from ui_theme.scheme import (
    ErrorColour,
    MutedColour,
)

from toad.client.keymap_browser import KeymapBrowsing, KeymapSave
from toad.client.line_blocks import MutedRole
from toad.keymap import KeyInvocationId
from pyqt_reactive.widgets.layout_metrics import UiGap
from toad.qt.presented_window import PresentedWindow
from toad.qt.tap_flash import QtPushButton
from toad.qt.qt_types import vbox, wrapped_label

class QtKeymapScreen(PresentedWindow, KeymapBrowsing):
    """Modal keymap browser: hint, search, focus filter, the action × mode table,
    the selection's summary, the keys field with Apply/Reset, and a status line."""

    dismiss_control = QDialog.accept

    def __init__(self, app: ClientApplication, focused: frozenset[KeyInvocationId]) -> None:
        super().__init__(app)
        self.app = app
        self.setWindowTitle(self.title)
        self.begin_browsing(app, focused)

        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)
        hint = wrapped_label(self.hint, self)
        app.renderer.bind_role_color(hint, MutedRole)
        layout.addWidget(hint)
        self.search = QLineEdit(self)
        self.search.setPlaceholderText(self.search_placeholder)
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.refresh_rows)
        layout.addWidget(self.search)
        self.focus_filter = QCheckBox(self.focus_filter_label, self)
        self.focus_filter.setChecked(True)
        self.focus_filter.toggled.connect(self.refresh_rows)
        layout.addWidget(self.focus_filter)

        self.table = QTableWidget(self)
        self.table.setColumnCount(1 + len(self.state.modes))
        self.table.setHorizontalHeaderLabels(("Action",) + self.state.mode_labels())
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        header = self.table.horizontalHeader()
        for col in range(self.table.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.cellClicked.connect(self.selection_changed)
        layout.addWidget(self.table, 1)

        self.summary = wrapped_label("", self)
        app.renderer.bind_role_color(self.summary, MutedRole)
        self.summary.hide()
        layout.addWidget(self.summary)
        controls = QHBoxLayout()
        controls.setSpacing(UiGap.normal)
        self.keys = QLineEdit(self)
        self.keys.setPlaceholderText(self.keys_placeholder)
        controls.addWidget(self.keys, 1)
        for label, act in (("Apply", self.apply_typed_keys), ("Reset", self.reset_selected_keys)):
            button = QtPushButton(label, self)
            button.clicked.connect(lambda _checked=False, act=act: self.app.run_operation(KeymapSave, act))
            controls.addWidget(button)
        layout.addLayout(controls)
        self.status = wrapped_label("", self)
        app.renderer.bind_role_color(self.status, MutedRole)
        self.status.hide()
        layout.addWidget(self.status)

        self.resize(680, 540)
        self.refresh_rows()

    def _fit_columns(self) -> None:
        """Keep Action readable on narrow viewports and stretch it to fill wide ones."""
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.table.resizeColumnsToContents()
        total = sum(self.table.columnWidth(c) for c in range(self.table.columnCount()))
        if total < self.table.viewport().width():
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)

    def resizeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        super().resizeEvent(event)
        self._fit_columns()

    # The native reads and writes `KeymapBrowsing` asks for.

    def selected_cell(self) -> tuple[int, int]:
        return self.table.currentRow(), self.table.currentColumn()

    def typed_keys(self) -> str:
        return self.keys.text()

    def search_text(self) -> str:
        return self.search.text()

    def focus_filter_on(self) -> bool:
        return self.focus_filter.isChecked()

    def show_rows(self, rows) -> None:
        scheme = self.app.renderer.scheme
        dim = QBrush(QColor(MutedColour.rgb(scheme).hex))
        conflict = QBrush(QColor(ErrorColour.rgb(scheme).hex))
        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            title = QTableWidgetItem(row.title)
            title.setFlags(Qt.ItemFlag.ItemIsEnabled)
            if row.dim:
                title.setForeground(dim)
            self.table.setItem(row_index, 0, title)
            for column_index, cell in enumerate(row.cells, start=1):
                item = QTableWidgetItem(cell.keys)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
                if cell.conflict:
                    item.setForeground(conflict)
                self.table.setItem(row_index, column_index, item)
        self._fit_columns()

    def show_selection(self, keys: str, summary: str, conflicts: str) -> None:
        self.keys.setText(keys)
        self.summary.setText(summary)
        self.summary.setVisible(bool(summary))
        self.status.setText(conflicts)
        self.status.setVisible(bool(conflicts))

    def show_status(self, text: str) -> None:
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def focus_keys(self) -> None:
        self.keys.setFocus()

    def forget_selection(self) -> None:
        self.table.setCurrentCell(-1, -1)
