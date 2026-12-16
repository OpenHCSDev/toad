"""Qt searchable, recent-first model picker over the shared `ModelSelectionCore`.

Mirrors Textual's `ModelSelection` (`widgets/model_selection.py`) and `CatalogField` /
`CatalogFieldSelection` (`widgets/comms_command_dialog.py`): fuzzy scoring, recent-first /
current-first ordering, highlight retention across refilters, and `ModelConfigOption`
binding all come from `toad.client.model_selection`. Importing this module registers
`QtCatalogField` on `QtValueEditor` for `ModelConfigOption`, so every Qt command form
(`start`, `configure`, `fork`) automatically uses the searchable model picker.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial

import shiboken6
from agent_comms.execution.config_options import ModelConfigOption
from toad.client.model_picker_core import (
    CatalogChoiceSelection,
    CatalogModelField,
    ModelSelectionCore,
    RankedModel,
    ResetsHighlight,
    RowPresenter,
)

from formbridge.forms.value_editing import ControlConstruction
from pyqt_reactive.forms.declared_editors import QtValueEditor
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QDialog, QLineEdit, QListWidget, QListWidgetItem, QPushButton, QWidget

from toad.client.model_selection import (
    ThreadModelChoiceView,
    ThreadModelPick,
    ThreadModelSelection,
    ThreadModelState,
)
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap
from toad.qt.presented_window import PresentedWindow
from toad.qt.qt_types import vbox, wrapped_label
from toad.no_worker import UnitTask
from toad.qt.thread_view import DeferredModelPicker
from toad.widget_contracts import DismissibleContract, DismissibleSubmitContract

class ModelListRows(RowPresenter):
    """A picker's rows as list items: a model row picks its model, a heading picks nothing."""

    def __init__(self, option_list: QListWidget, role: Qt.ItemDataRole) -> None:
        self.option_list = option_list
        self.role = role

    def model_row(self, entry: RankedModel) -> None:
        item = QListWidgetItem(entry.plain_label)
        item.setData(self.role, entry.choice.value)
        if entry.choice.description:
            item.setToolTip(entry.choice.description)
        self.option_list.addItem(item)

    def heading_row(self, text: str) -> None:
        item = QListWidgetItem(text)
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        font = item.font()
        font.setBold(True)
        item.setFont(font)
        self.option_list.addItem(item)

class QtModelSelection(
    ModelSelectionCore,
    QWidget,
    DismissibleSubmitContract,
    metaclass=PyQtWidgetMeta,
):
    """Searchable, recently-used-first model picker widget on Qt."""

    MODEL_ID_ROLE = Qt.ItemDataRole.UserRole

    def __init__(
        self,
        *,
        on_selected: Callable[[str], None],
        on_dismiss: Callable[[], None],
        on_connect: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        self._on_selected = on_selected
        self._on_dismiss = on_dismiss
        self._on_connect = on_connect
        super().__init__(parent)
        self.init_model_selection()
        self._recents_task: UnitTask | None = None
        self.search_input = QLineEdit(self)
        self.search_input.setObjectName("toad-filter-input")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._on_search_changed)
        self.search_input.returnPressed.connect(self.submit)
        self.search_input.installEventFilter(self)

        self.count_label = wrapped_label("", self)
        self.count_label.setObjectName("toad-filter-footer")
        self.option_list = QListWidget(self)
        self.option_list.setObjectName("toad-filter-list")
        self.option_list.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.option_list.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.option_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.option_list.currentRowChanged.connect(self._on_row_highlighted)
        self.option_list.itemClicked.connect(self._on_item_activated)
        self.option_list.itemActivated.connect(self._on_item_activated)

        self.connect_button = QPushButton("Connect a provider…", self)
        self.connect_button.clicked.connect(self.connect_provider)

        layout = vbox(self, margins=(0, 0, 0, 0), spacing=UiGap.normal)
        layout.addWidget(self.search_input)
        layout.addWidget(self.count_label)
        layout.addWidget(self.option_list, 1)
        layout.addWidget(self.connect_button)

    @property
    def selection_active(self) -> bool:
        return shiboken6.isValid(self) and self.isVisible()

    def open_selection(self) -> None:
        """Reset search state, rank choices immediately, and load recents asynchronously."""
        self._open_generation += 1
        self.refilter = ResetsHighlight()
        self.recent_ids = []
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        self.filter_models(self.refilter)
        self.search_input.setFocus()
        self._start_recents(self._open_generation, self.history_scope)

    def _start_recents(self, generation: int, scope: str) -> None:
        if self._recents_task is not None and not self._recents_task.done():
            self._recents_task.cancel()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._recents_task = asyncio.ensure_future(self._load_recents(generation, scope))

    async def _load_recents(self, generation: int, scope: str) -> None:
        recent = await self.recent_choices(scope)
        self.apply_recents(generation, scope, recent)

    def search_query(self) -> str:
        return self.search_input.text()

    def restart_search(self) -> None:
        self.search_input.blockSignals(True)
        self.search_input.clear()
        self.search_input.blockSignals(False)
        self.search_input.setFocus()

    def highlighted_model_id(self) -> str | None:
        current_item = self.option_list.currentItem()
        return current_item.data(self.MODEL_ID_ROLE) if current_item is not None else None

    def begin_model_rows(self) -> ModelListRows:
        self.option_list.blockSignals(True)
        self.option_list.clear()
        return ModelListRows(self.option_list, self.MODEL_ID_ROLE)

    def commit_model_rows(
        self,
        presenter: ModelListRows,
        highlighted_index: int | None,
        summary: str,
    ) -> None:
        self.option_list.setCurrentRow(highlighted_index if highlighted_index is not None else -1)
        self.option_list.blockSignals(False)
        self.count_label.setText(summary)
        self.search_input.setPlaceholderText(self.search_placeholder)
        self.connect_button.setEnabled(self.can_connect_provider)

    def _on_search_changed(self, _text: str) -> None:
        self.search_changed()

    def _on_row_highlighted(self, _row: int) -> None:
        self.note_highlight_moved()

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        model_id = item.data(self.MODEL_ID_ROLE)
        if model_id is not None:
            self.select_model(model_id)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # type: ignore[override]
        if watched is self.search_input and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                self._step_highlight(1)
                return True
            if key == Qt.Key.Key_Up:
                self._step_highlight(-1)
                return True
            if key == Qt.Key.Key_Escape:
                self.dismiss_control()
                return True
        return super().eventFilter(watched, event)

    def _step_highlight(self, step: int) -> None:
        """Move to the next row a pick can take, over headings, staying put at either end."""
        end = -1 if step < 0 else self.option_list.count()
        rows = range(self.option_list.currentRow() + step, end, step)
        for row in rows:
            if self.option_list.item(row).flags() & Qt.ItemFlag.ItemIsSelectable:
                self.option_list.setCurrentRow(row)
                return

    def select_model(self, model_id: str) -> None:
        self._on_selected(model_id)

    def dismiss_control(self) -> None:
        self._on_dismiss()

    def connect_provider(self) -> None:
        self._on_connect()

class QtCatalogFieldSelection(CatalogChoiceSelection, QtModelSelection):
    """Qt model selection bound to a `QtCatalogField` editor."""

    def __init__(
        self,
        editor: CatalogModelField,
        *,
        on_selected: Callable[[str], None],
        on_dismiss: Callable[[], None],
        on_connect: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        self.editor = editor
        super().__init__(
            on_selected=on_selected,
            on_dismiss=on_dismiss,
            on_connect=on_connect,
            parent=parent,
        )

class QtThreadModelSelection(ThreadModelSelection, QtModelSelection):
    """The thread tab's model picker on Qt, over Core's state for the thread."""

    def __init__(
        self,
        model_state: ThreadModelState,
        history_scope: str,
        *,
        on_picked: Callable[[ThreadModelPick], None],
        on_dismiss: Callable[[], None],
        parent: QWidget | None = None,
    ) -> None:
        self.model_state = model_state
        self.history_scope = history_scope
        self._on_picked = on_picked
        super().__init__(
            on_selected=self.select_model,
            on_dismiss=on_dismiss,
            on_connect=self.connect_provider,
            parent=parent,
        )

    def choose_pick(self, pick: ThreadModelPick) -> None:
        self._on_picked(pick)

class QtModelChoiceDialog(PresentedWindow, DismissibleContract, metaclass=PyQtWidgetMeta):
    """Modal `PresentedWindow` hosting a `QtModelSelection` without a nested event loop."""

    dismiss_control = QDialog.reject

    def __init__(
        self,
        selection_factory: Callable[[QtModelChoiceDialog], QtModelSelection],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Choose model")
        self.chosen: str | None = None
        self._connect_task: asyncio.Task | None = None
        self.finished.connect(self._finish_connection)
        self.selection = selection_factory(self)
        layout = vbox(self, margins=(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame), spacing=UiGap.normal)
        layout.addWidget(self.selection)
        self.resize(520, 480)

    def bind_window_renderer(self, renderer: QtLineRenderer) -> None:
        renderer.themed(self, partial(self.paint_filter_list_theme, renderer))

    @classmethod
    def for_catalog_field(cls, editor: QtCatalogField, parent: QWidget | None = None) -> QtModelChoiceDialog:
        return cls(
            lambda dialog: QtCatalogFieldSelection(
                editor,
                on_selected=dialog._accept_model,
                on_dismiss=dialog.reject,
                on_connect=dialog._connect_provider,
                parent=dialog,
            ),
            parent,
        )

    def _accept_model(self, model_id: str) -> None:
        self.chosen = model_id
        self.accept()

    def _connect_provider(self) -> None:
        if self._connect_task is None or self._connect_task.done():
            self._connect_task = asyncio.ensure_future(self.selection.connect_catalog_provider())
            self._connect_task.add_done_callback(self._connected)

    def _connected(self, task: asyncio.Task) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            self.selection.editor.command_draft.draft_failed(error)

    def _finish_connection(self, result: int) -> None:
        if self._connect_task is not None:
            self._connect_task.cancel()

    def open_picker(self) -> None:
        self.open()
        self.selection.open_selection()

class QtThreadModelChoiceDialog(ThreadModelChoiceView, QtModelChoiceDialog):
    """The thread tab's picker dialog: it closes on a pick, the model with its options."""

    def __init__(
        self, model_state: ThreadModelState, history_scope: str, parent: QWidget | None = None,
    ) -> None:
        self.bind_thread_model_choice(model_state, history_scope)
        super().__init__(
            lambda dialog: QtThreadModelSelection(
                model_state,
                history_scope,
                on_picked=self._accept_pick,
                on_dismiss=self.reject,
                parent=dialog,
            ),
            parent,
        )
        self.picked: ThreadModelPick | None = None

    def _accept_pick(self, pick: ThreadModelPick) -> None:
        self.picked = pick
        self.accept()

class QtCatalogField(
    CatalogModelField,
    ControlConstruction,
    QtValueEditor,
    QPushButton,
    metaclass=PyQtWidgetMeta,
    shows=(ModelConfigOption,),
):
    """Qt sibling of Textual's `CatalogField`: opens `QtModelChoiceDialog` on click."""

    def bind_control(self) -> None:
        self._dialog: QtModelChoiceDialog | None = None
        self.clicked.connect(self.choose)
        self.paint()

    def paint(self) -> None:
        self.setText(self.catalog_label())

    def choose(self) -> None:
        dialog = QtModelChoiceDialog.for_catalog_field(self, self.window())
        self._dialog = dialog
        dialog.finished.connect(self._dialog_finished)
        dialog.open_picker()

    def _dialog_finished(self, result: int) -> None:
        dialog, self._dialog = self._dialog, None
        if dialog is None:
            return
        chosen = dialog.chosen
        dialog.deleteLater()
        if chosen is not None and self._accepted_while_valid(result):
            self.apply_catalog_choice(chosen)
            self.paint()

    def _accepted_while_valid(self, result: int) -> bool:
        return result == int(QDialog.DialogCode.Accepted) and bool(shiboken6.isValid(self))

class ThreadDeferredModelPicker(DeferredModelPicker):
    @classmethod
    def create_dialog(cls, state: ThreadModelState, scope: str, app) -> QtThreadModelChoiceDialog:
        return QtThreadModelChoiceDialog(state, scope, app)
