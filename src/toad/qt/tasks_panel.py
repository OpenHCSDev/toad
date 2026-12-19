"""Native task picker over original Core records and the shared output reader."""

from agent_comms.transport.terminal_wire import TerminalGeometry
from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import QComboBox, QLabel, QWidget

from toad.client.task_panel import TaskPanelView
from toad.client.view_settings import ViewSettingsOwner
from toad.qt.metrics import UiGap
from toad.qt.placement import DeferredSidebarPanel
from toad.qt.qt_types import QtThreadSidebarPanelBody, hbox, vbox
from toad.qt.tap_flash import QtPushButton
from toad.qt.terminal_surface import QtTerminalView
from toad.thread_sidebar_declarations import TasksSidebarPanel


class QtTasksPanel(TaskPanelView, QtThreadSidebarPanelBody):
    screen_view: QtTerminalView
    panel_type = TasksSidebarPanel

    def __init__(self, app, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self._app = app
        self.init_task_view()
        layout = vbox(self, spacing=UiGap.tight)
        picker = hbox(spacing=UiGap.tight)
        self.choice = QComboBox(self)
        self.choice.setMinimumWidth(0)
        self.choice.currentIndexChanged.connect(self.select_task)
        refresh = QtPushButton("Refresh", self)
        refresh.clicked.connect(self.request_task_catalog)
        picker.addWidget(self.choice, 1)
        picker.addWidget(refresh)
        layout.addLayout(picker)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.screen_view = QtTerminalView(app.renderer, self)
        self.screen_view.setObjectName("toad-task-screen")
        self.screen_view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.screen_view.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, False)
        self.screen_view.resized.connect(self._resized)
        layout.addWidget(self.screen_view, 1)
        self.present_task_choices(0)
        self.present_no_task()
        app.renderer.themed(self, self._paint_theme)

    @property
    def task_geometry(self) -> TerminalGeometry:
        return self.screen_view.terminal_geometry

    def _resized(self, width: int, height: int) -> None:
        self.task_output.resize(width, height)

    def bind(self, view: ViewSettingsOwner) -> None:
        self.bind_task_scope(view)

    def present_task_choices(self, selected: int) -> None:
        with QSignalBlocker(self.choice):
            self.choice.clear()
            self.choice.addItems([choice.label for choice in self.task_choices])
            self.choice.setCurrentIndex(selected)

    def present_task_status(self, text: str) -> None:
        self.status.setText(text)

    def present_task_tooltip(self, text: str) -> None:
        self.status.setToolTip(text)

    def _paint_theme(self) -> None:
        self.setStyleSheet(self._app.renderer.form_controls_sheet())

    def retire(self) -> None:
        self.retire_task_view()
        super().retire()


class TasksPanelDeferredSidebarPanel(DeferredSidebarPanel):
    @classmethod
    def create(cls, pane) -> QtTasksPanel:
        return QtTasksPanel(pane.app, pane)
