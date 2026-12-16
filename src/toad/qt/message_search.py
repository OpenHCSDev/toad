"""Qt full-text message search dialog over the shared ``MessageSearchView`` owner."""

from __future__ import annotations

import asyncio

from agent_comms.messaging.message_search_wire import MessageSearchHit
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QPushButton, QWidget

from toad.client.message_search import MessageSearchView
from toad.qt.presented_window import PresentedWindow
from toad.qt.qt_types import as_qwidget, populate_list_widget


class QtMessageSearchDialog(PresentedWindow, MessageSearchView):
    """Modal full-text search across bus messages for Qt."""

    _HIT_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, app, parent: QWidget | None = None) -> None:
        qt_parent = parent if parent is not None else as_qwidget(app)
        super().__init__(qt_parent)
        self._app = app
        self._tasks: set[asyncio.Task] = set()
        self.init_message_search("#any")
        self.setWindowTitle("Search messages")
        self.resize(620, 460)

        self.search_button = QPushButton("Search", self)
        self.search_button.clicked.connect(self._run_search)
        _, self.query_input, self.results, footer = self.build_filter_list(
            placeholder=self.SEARCH_PLACEHOLDER,
            footer_text=self.SEARCH_IDLE_STATUS,
            header_extra=self.search_button,
        )
        assert footer is not None
        self.status_label = footer
        self.query_input.returnPressed.connect(self._run_search)
        self.results.itemActivated.connect(lambda _item: self._open_selected())

        self.query_input.setFocus()

    def _run_search(self) -> None:
        task = asyncio.ensure_future(
            self.execute_search(
                self.query_input.text(),
                lambda: self.active_core(self._app),
                self._app.preparation.run_thread,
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

    def apply_search_results(
        self,
        rows: tuple[tuple[MessageSearchHit, str], ...],
        summary: str,
    ) -> None:
        populate_list_widget(
            self.results,
            (
                (label, hit, f"#{hit.seq} · {hit.sender} → {hit.target} · {hit.timestamp}")
                for hit, label in rows
            ),
            role=int(self._HIT_ROLE),
        )
        self.status_label.setText(summary)

    def present_search_error(self, message: str) -> None:
        self.status_label.setText(message)
