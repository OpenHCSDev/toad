"""Qt settings screen backed directly by ``pyqt_reactive.ConfigWindow`` (OpenHCS blueprint).

``ToadConfigWindow`` keeps the ``PresentedWindow`` lifecycle; ``SettingsSession`` owns
taking unfinished edits before a save and discard. Live hierarchy navigation,
reset-to-inherited, Help and View Code come from OpenHCS's Config window.
"""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QWidget

from toad.qt.config_window import (
    ConfigSaveParticipant,
    ConfigWindowTabSpec,
    ToadConfigWindow,
)
from toad.qt.placement import finish_typing
from toad.qt.window import QtToadApp
from toad.settings_editing import SettingsSession


class QtSettingsScreen(SettingsSession, ToadConfigWindow):
    """Modal settings editor hosted by ``pyqt_reactive.ConfigWindow``."""

    closed = Signal()

    def __init__(self, app: QtToadApp, parent: QWidget | None = None) -> None:
        self.app = app
        save_participant = ConfigSaveParticipant(
            apply=lambda _config: self.edited_settings.save_sync(),
            rollback=lambda _config: self.edited_settings.discard(),
        )
        super().__init__(
            tabs=(
                ConfigWindowTabSpec(
                    state=self.edited_settings.state,
                    save_participant=save_participant,
                ),
            ),
            parent=parent or app,
            scope_id=self.edited_settings.state.scope_id,
            title_text="Settings",
        )
        self.resize(980, 720)
        self.start_editing()

    def finish(self) -> None:
        finish_typing(self)

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt override)
        self.finish()
        if self.finish in self.edited_settings.open_edits:
            self.stop_editing()
        self.edited_settings.save_sync()
        self.closed.emit()
        super().closeEvent(event)
