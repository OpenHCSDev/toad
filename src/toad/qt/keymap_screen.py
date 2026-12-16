"""Qt's keymap browser: the shared `KeymapBrowsing` flow drawn in Qt.

Opened by `QtToadApp.open_keymap_browser`. The words, the filter, what a selected cell
fills in, Apply/Reset and how a result shows are inherited from the flow Textual's
`KeymapScreen` inherits; this module adds only Qt widgets and their reads and writes.
"""

from __future__ import annotations


from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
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
from toad.qt.metrics import UiGap
from toad.qt.presented_window import PresentedWindow
from toad.qt.tap_flash import QtPushButton
from toad.qt.qt_types import vbox, wrapped_label

class QtKeymapScreen(PresentedWindow, KeymapBrowsing):
    """Modal keymap browser: heading, search, focus filter, the action × mode table,
    the selection's summary, the keys field with Apply/Reset/Close, and a status line."""

    def __init__(self, app: ClientApplication, focused: frozenset[KeyInvocationId]) -> None:
        super().__init__(app)
        self.app = app
        self.setWindowTitle("Keyboard shortcuts")
        self.begin_browsing(app, focused)

        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)
        heading = QLabel(self.heading, self)
        heading.setStyleSheet("font-weight: bold;")
        layout.addWidget(heading)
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
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for col in range(1, self.table.columnCount()):
            header.setSectionResizeMode(col, QHeaderView.ResizeMode.ResizeToContents)
        self.table.cellClicked.connect(self.selection_changed)
        layout.addWidget(self.table, 1)

        self.summary = wrapped_label("", self)
        app.renderer.themed(self.summary, lambda: self.summary.setStyleSheet(app.renderer.color_style(MutedRole)))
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
        close = QtPushButton("Close", self)
        close.clicked.connect(self.accept)
        controls.addWidget(close)
        layout.addLayout(controls)
        self.status = wrapped_label("", self)
        app.renderer.themed(self.status, lambda: self.status.setStyleSheet(app.renderer.color_style(MutedRole)))
        layout.addWidget(self.status)

        self.resize(680, 540)
        self.refresh_rows()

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

    def show_selection(self, keys: str, summary: str, conflicts: str) -> None:
        self.keys.setText(keys)
        self.summary.setText(summary)
        self.status.setText(conflicts)

    def show_status(self, text: str) -> None:
        self.status.setText(text)

    def focus_keys(self) -> None:
        self.keys.setFocus()

    def forget_selection(self) -> None:
        self.table.setCurrentCell(-1, -1)
