"""Qt full-text message search dialog over the shared ``MessageSearchView`` owner."""

from __future__ import annotations

import asyncio

from agent_comms.messaging.message_search_wire import MessageSearchHit, MessageSearchResult
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    FloatToneColour,
    ForegroundColour,
    MutedColour,
    RuleColour,
)

from toad.client.message_search import MessageSearchView
from toad.qt.metrics import UiGap
from toad.qt.presented_window import PresentedWindow


class QtMessageSearchDialog(PresentedWindow, MessageSearchView, QDialog):
    """Modal full-text search across bus messages for Qt."""

    _HIT_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, app, parent: QWidget | None = None) -> None:
        qt_parent = parent if parent is not None else (app if isinstance(app, QWidget) else None)
        super().__init__(qt_parent)
        self._app = app
        self._tasks: set[asyncio.Task] = set()
        self.init_message_search("#any")
        self.setWindowTitle("Search messages")
        self.resize(620, 460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.dialog, UiGap.dialog, UiGap.dialog, UiGap.dialog)
        layout.setSpacing(UiGap.tight)

        top = QHBoxLayout()
        top.setSpacing(UiGap.tight)
        self.query_input = QLineEdit(self)
        self.query_input.setObjectName("toad-search-input")
        self.query_input.setPlaceholderText("Search messages across channels and DMs…")
        self.query_input.setClearButtonEnabled(True)
        self.query_input.returnPressed.connect(self._run_search)
        self.query_input.installEventFilter(self)
        self.search_button = QPushButton("Search", self)
        self.search_button.clicked.connect(self._run_search)
        top.addWidget(self.query_input, 1)
        top.addWidget(self.search_button)
        layout.addLayout(top)

        self.results = QListWidget(self)
        self.results.setObjectName("toad-search-results")
        self.results.itemActivated.connect(lambda _item: self._open_selected())
        layout.addWidget(self.results, 1)

        self.status_label = QLabel("Type a query and press Enter · Esc close", self)
        self.status_label.setObjectName("toad-search-status")
        layout.addWidget(self.status_label)

        app.renderer.themed(self, self._paint_theme)
        self.query_input.setFocus()

    def _paint_theme(self) -> None:
        r = self._app.renderer
        fg = r.theme(ForegroundColour)
        muted = r.theme(MutedColour)
        bg = r.theme(BackgroundColour)
        surface = r.theme(FloatToneColour)
        rule = r.theme(RuleColour)
        accent = r.theme(AccentColour)
        self.setStyleSheet(
            f"QDialog {{ background: {surface}; color: {fg}; }}"
            f"#toad-search-input, #toad-search-results {{ background: {bg}; color: {fg};"
            f" border: 1px solid {rule}; border-radius: 4px; padding: 4px; }}"
            f"#toad-search-input:focus {{ border-color: {accent}; }}"
            f"#toad-search-status {{ color: {muted}; }}"
            f"QPushButton {{ background: {surface}; color: {fg}; border: 1px solid {rule};"
            f" border-radius: 4px; padding: 4px 10px; }}"
        )

    def _core(self) -> object | None:
        current = self._app.coordination_access.open_current()
        return current.core if current is not None else None

    def _run_search(self) -> None:
        task = asyncio.ensure_future(
            self.execute_search(
                self.query_input.text(), self._core, self._app.preparation.run_thread
            )
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _open_selected(self) -> None:
        item = self.results.currentItem()
        if item is None:
            return
        hit: MessageSearchHit = item.data(self._HIT_ROLE)
        self.accept()
        self.invoke_hit_navigation(self._app, hit, schedule=asyncio.ensure_future)

    def present_search_results(self, result: MessageSearchResult) -> None:
        self.results.clear()
        for hit in result.hits:
            row = QListWidgetItem(self.format_hit_row(hit))
            row.setData(self._HIT_ROLE, hit)
            row.setToolTip(f"#{hit.seq} · {hit.sender} → {hit.target} · {hit.timestamp}")
            self.results.addItem(row)
        if self.results.count():
            self.results.setCurrentRow(0)
        self.status_label.setText(
            f"{len(result.hits)} matches (scanned {result.scanned} recent messages)"
        )

    def present_search_error(self, message: str) -> None:
        self.status_label.setText(message)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt virtual
        if watched is self.query_input and event.type() == QEvent.Type.KeyPress:
            key = event.key()  # type: ignore[attr-defined]
            if key == Qt.Key.Key_Down and self.results.count():
                self.results.setCurrentRow(min(self.results.currentRow() + 1, self.results.count() - 1))
                return True
            if key == Qt.Key.Key_Up and self.results.count():
                self.results.setCurrentRow(max(self.results.currentRow() - 1, 0))
                return True
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(watched, event)
