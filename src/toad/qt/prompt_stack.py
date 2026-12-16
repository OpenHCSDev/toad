"""The rows under a Qt thread view's transcript, painted from `toad.client.prompt_stack`.

Each class inherits the parent its Textual sibling inherits and adds only Qt paint:
`QtFlash` ↔ `Flash` (`FlashNotice`), `QtStatusLine`/`QtInfoBar` ↔ `StatusLine`/`InfoBar`
(`SettingVisible`), `QtEditingModeBadge` ↔ `EditingModeLabel` (`EditingModeBadge`). The thread's
bar (Textual's `SessionDetails`) is `toad.qt.composer_strip`.
"""

from __future__ import annotations


from agent_comms.ui_model.delivery import DeliveryView
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.fitted_text import ElidedLine, WrappedText
from ui_theme.scheme import BackgroundColour, RuleColour, SecondaryColour

from toad.client.commands import ConversationCommands, OpensStatus
from toad.client.composer_host import ComposerHost
from toad.client.line_blocks import FailureRole
from toad.client.prompt_stack import (
    DeliveryDetailsPage,
    EditingModeBadge,
    SettingVisible,
)
from toad.client.view_settings import SettingsReading
from toad.flash_host import FlashNotice, FlashTone
from toad.key_modes import Standard
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap
from toad.qt.presented_window import PresentedWindow
from toad.qt.scrolled_page import QtScrolledPage
from toad.qt.qt_types import single_shot_timer


class QtFlash(FlashNotice, ElidedLine, metaclass=PyQtWidgetMeta):
    """The centred transient notice, tinted by its tone over the transcript background."""

    def __init__(self, app, renderer: QtLineRenderer) -> None:
        super().__init__()
        self.app, self.renderer = app, renderer
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.timer = single_shot_timer(self.hide_flash, parent=self)
        self.hide()

    def show_flash(self, content, tone: type[FlashTone]) -> None:
        scheme = self.renderer.scheme
        ink = tone.colour.rgb(scheme)
        tint = BackgroundColour.rgb(scheme).blend(ink, 0.1)
        self.renderer.apply_sheet(self, f"color: {ink.hex}; background: {tint.hex}")
        self.setText(str(content))
        self.show()

    def hide_flash(self) -> None:
        self.hide()

    def stop_flash_timer(self) -> None:
        self.timer.stop()

    def start_flash_timer(self, seconds: float) -> None:
        self.timer.start(int(seconds * 1000))


class QtInputDeliveryDetails(PresentedWindow, DeliveryDetailsPage, metaclass=PyQtWidgetMeta):
    """Textual's `InputDeliveryDetails` as a dialog; `DeliveryDetailsPage` owns its text.

    A Qt thread view has no input-delivery observation, so the delivery is the view's
    `DeliveryView` answer and there are no earlier notices to load or clear."""

    def __init__(self, parent: QWidget, renderer: QtLineRenderer, overview: str,
                 delivery: DeliveryView) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.details_title)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.frame, UiGap.frame, UiGap.frame, UiGap.frame)
        layout.setSpacing(UiGap.normal)
        heading = WrappedText(self.details_title)
        heading.setStyleSheet("font-weight: bold;")
        layout.addWidget(heading)
        scroll = QtScrolledPage(self)
        scroll.column.setSpacing(UiGap.tight)
        # Each line joins the layout (and so gets its parent) before its visibility is set: a
        # parentless widget made visible becomes its own top-level window, which deadlocks
        # Android's accessibility bridge against its EGL surface (SIGABRT).
        error = WrappedText(self.error_text(delivery, ""))
        scroll.column.addWidget(error)
        renderer.bind_role_color(error, FailureRole)
        error.setVisible(bool(error.text()))
        body = WrappedText(overview)
        scroll.column.addWidget(body)
        body.setVisible(bool(overview))
        pending = WrappedText(self.pending_explanation)
        scroll.column.addWidget(pending)
        pending.setVisible(bool(delivery.current))
        scroll.column.addWidget(WrappedText(delivery.pending_records_text()))
        scroll.column.addWidget(WrappedText(delivery.history_summary))
        scroll.column.addStretch(1)
        layout.addWidget(scroll, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class QtSettingVisibility(SettingVisible, SettingsReading):
    """A Qt row the shared `SettingVisible` setting shows when the row is shown, as Textual's
    `SettingVisibility` applies it on mount. The row is handed the view it sits in."""

    def show_setting(self, visible: bool) -> None:
        if self.isHidden() == visible:
            self.setVisible(visible)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self.apply_setting_visibility()


class QtStatusLine(OpensStatus, QtSettingVisibility, ElidedLine, setting="ui.status_line", metaclass=PyQtWidgetMeta):
    """The info bar's status, right-aligned in the secondary ink, as Textual's `StatusLine`."""

    configuration_scope: ComposerHost

    def show_setting(self, visible: bool) -> None:
        super().show_setting(visible)
        self._info_bar.sync_visibility()

    @property
    def has_setting_content(self) -> bool:
        return bool(self.text().strip())

    def __init__(self, scope: ComposerHost, renderer: QtLineRenderer, info_bar: QtInfoBar) -> None:
        super().__init__()
        self.configuration_scope = scope
        self._info_bar = info_bar
        self.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        renderer.themed(self, lambda: self.setStyleSheet(renderer.colour_style(SecondaryColour)))

    @property
    def status_owner(self) -> ConversationCommands:
        return self.configuration_scope

    def present_status(self, status) -> None:
        text = str(status)
        self.setText(text)
        self.setToolTip(text)
        self.apply_setting_visibility()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        """Activate the shared status action."""
        self.activate()
        event.accept()


class QtEditingModeBadge(EditingModeBadge, QLabel, metaclass=PyQtWidgetMeta):
    """The editing mode in reverse video beside the input controls.

    Hidden when vim/modal editing is off (`Standard`), so non-vim mobile composers do not
    spend a full row advertising `STANDARD`."""

    def __init__(self, renderer: QtLineRenderer, parent: QWidget) -> None:
        super().__init__(parent)
        renderer.themed(self, lambda: self.setStyleSheet(
            f"color: {renderer.theme(self.badge_foreground)};"
            f" background: {renderer.theme(self.badge_background)};"
            f" border: 1px solid {renderer.theme(RuleColour)}; border-radius: 3px;"
            " padding: 0 5px;"))
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.hide()

    def present_editing_mode(self, mode, focused: bool) -> None:
        shown = mode if focused else Standard()
        if mode.shows_badge:
            self.show_mode_label(shown.label)
            self.show()
        else:
            self.setText("")
            self.hide()
        self.updateGeometry()

    def show_mode_label(self, label: str) -> None:
        self.setText(label)


class QtInfoBar(QtSettingVisibility, QWidget, setting="ui.info_bar", metaclass=PyQtWidgetMeta):
    """Under the prompt frame: directory, status and queue hint when they have content.
    An enabled but empty bar gives its room back to history."""

    @property
    def has_setting_content(self) -> bool:
        return not self.row_layout.isEmpty()

    def __init__(self, scope: ComposerHost, renderer: QtLineRenderer, parent: QWidget) -> None:
        # Parented at construction: a parentless widget shown is a top-level window with its
        # own EGL surface, which deadlocks Android's accessibility bridge (SIGABRT "Failed
        # to acquire deadlock protector … eglSurface()").
        super().__init__(parent)
        self.configuration_scope = scope
        self.path = ElidedLine()
        renderer.themed(self.path, lambda: self.path.setStyleSheet(renderer.colour_style(SecondaryColour)))
        self.path.hide()
        self.status = QtStatusLine(scope, renderer, self)
        self.row_layout = layout = QHBoxLayout(self)
        layout.setContentsMargins(UiGap.frame, 0, UiGap.frame, UiGap.tight)
        layout.setSpacing(UiGap.loose)
        layout.addWidget(self.path, 1)
        # Without a path (a message prompt) the free space sits left of the status, so the
        # Status keeps to the right edge as Textual docks it.
        layout.addStretch(0)
        layout.addWidget(self.status)
        self._sync_line_height()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == event.Type.FontChange:
            self._sync_line_height()

    def _sync_line_height(self) -> None:
        margins = self.layout().contentsMargins()
        self.setFixedHeight(self.fontMetrics().height() + margins.top() + margins.bottom())

    def sync_visibility(self) -> None:
        self.apply_setting_visibility()

    def show_path(self, path: str) -> None:
        self.path.setText(path)
        self.path.setToolTip(path)
        self.path.setVisible(bool(path))
        self.sync_visibility()
