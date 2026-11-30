"""The application states a listener moves through for one announcement."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication


def settled_states(announced: Qt.ApplicationState) -> tuple[Qt.ApplicationState, ...]:
    """The announced state, then the one the application is in now where that differs.

    Qt sets its state before it announces it, and a change that arrives while an earlier one is
    still being delivered is announced first. On the phone, 2026-11-30, a quick leave and return
    was announced Active, Suspended, Inactive, in the reverse of what happened, and the app stayed
    suspended in front of its reader. The announced state did happen, so a suspension still
    reconnects; the current one has the last word."""
    return tuple(dict.fromkeys((announced, QApplication.applicationState())))
