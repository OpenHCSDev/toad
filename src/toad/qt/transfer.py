"""Qt transfer dialogs render the same Formbridge drafts as Textual."""

from __future__ import annotations

from pyqt_reactive.forms.declared_form import DeclaredForm
from pyqt_reactive.theming import ColorScheme
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QVBoxLayout, QWidget

from toad.client.connection import CapturedSource
from toad.client.transfer_forms import ThreadImportForm, TransferForm, WireExportForm
from toad.client.transfers import Transfer, TransferHost
from toad.qt.menu import QtMenu
from toad.qt.metrics import UiGap
from toad.qt.presented_window import PresentedWindow
from toad.qt.scrolled_page import QtScrolledPage


class QtTransferDialog(PresentedWindow, TransferForm, QDialog):
    """The native frame around a transfer's declared fields and submit/cancel actions."""

    def __init__(self, host: TransferHost, selected: CapturedSource, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._host = host
        self.begin(selected)
        self.setWindowTitle(self.heading)
        self.setModal(True)
        self.resize(560, 540)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.dialog, UiGap.dialog, UiGap.dialog, UiGap.dialog)
        layout.setSpacing(UiGap.normal)
        header = QLabel(self.heading)
        header.setWordWrap(True)
        layout.addWidget(header)
        scheme = QtMenu.of(self.presentation_host()).renderer.scheme
        self.form: DeclaredForm = DeclaredForm(self.state, ColorScheme.from_theme(scheme), self)
        scroll = QtScrolledPage(self)
        scroll.column.addWidget(self.form)
        layout.addWidget(scroll, 1)
        self._error = QLabel("")
        self._error.setWordWrap(True)
        layout.addWidget(self._error)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok)
        ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        ok.setText(self.submit_label)
        ok.setDefault(True)
        buttons.accepted.connect(self.confirm_request)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.finished.connect(self.release_form)

    def release_form(self) -> None:
        self.close_form()
        self.form.leave_state()

    def show_error(self, text: str) -> None:
        self._error.setText(text)

    def submit(self, request: Transfer) -> None:
        self._host.start_transfer_task(request, self.selected)
        self.accept()


class QtWireExportDialog(WireExportForm, QtTransferDialog):
    """Export's shared draft in a Qt dialog."""


class QtThreadImportDialog(ThreadImportForm, QtTransferDialog):
    """Import's shared draft in a Qt dialog."""
