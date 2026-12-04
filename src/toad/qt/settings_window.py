"""Qt's dedicated app-level Global Settings window.

Opened by ``QtToadApp.edit_settings`` (hamburger menu → Settings / ``s``). Reuses
``QtSettingsProperties`` pinned to ``GlobalSettingsScope()`` (``""``, neutral
``RootScopeColorScheme``) so global preferences live in their own window while each
view's right sidebar edits only that view's object scope.
"""

from __future__ import annotations

from agent_comms.registry.agent_settings_wire import GlobalSettingsScope
from PySide6.QtWidgets import QDialog, QHBoxLayout, QVBoxLayout
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.shared.scoped_border_mixin import ScopedBorderMixin
from ui_theme.scheme import BackgroundColour, ForegroundColour

from toad.qt.metrics import UiGap
from toad.qt.placement import QtSettingsProperties
from toad.qt.presented_window import PresentedWindow
from toad.qt.tap_flash import QtPushButton


class QtGlobalSettingsWindow(
    PresentedWindow, ScopedBorderMixin, QDialog, metaclass=PyQtWidgetMeta
):
    """App-level Global Settings dialog bound to ``GlobalSettingsScope()``."""

    def __init__(self, app) -> None:
        super().__init__(app)
        self.app = app
        self.scope_id = GlobalSettingsScope().scope_id
        self.setWindowTitle("Global Settings")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.dialog, UiGap.dialog, UiGap.dialog, UiGap.dialog)
        layout.setSpacing(UiGap.loose)

        self.settings_panel = QtSettingsProperties(
            app,
            None,
            app.renderer,
            self,
            scope=GlobalSettingsScope(),
        )
        layout.addWidget(self.settings_panel, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        close = QtPushButton("Close", self)
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)

        self.resize(640, 720)
        app.renderer.themed(self, self.paint_colours)
        self.init_scope_border()

    def paint_colours(self) -> None:
        bg = self.app.renderer.theme(BackgroundColour)
        fg = self.app.renderer.theme(ForegroundColour)
        border = (
            self._scope_color_scheme.to_stylesheet_step_window_border()
            if self._scope_color_scheme is not None
            else ""
        )
        self.setStyleSheet(f"QDialog {{ background-color: {bg}; color: {fg}; {border} }}")

    def done(self, result: int) -> None:  # type: ignore[override]
        if self.settings_panel.settings_panel_alive():
            self.settings_panel.release_page()
            self.app.saved_settings.save_sync()
        super().done(result)
