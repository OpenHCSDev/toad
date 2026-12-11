"""Inputs for the existing agent-comms export and thread-import operations."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from time import monotonic

from agent_comms.nominal.field_codec import boundary_decoder
from agent_comms.transport.progress import (
    WireExportProgress,
)
from textual import on
from textual.app import ComposeResult
from textual.color import Color
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.css.native import Keyword, NativeDeclaration, Percent, Variable
from textual.css.scalar import Scalar, Unit
from textual.css.styles import Styles
from textual.events import Unmount
from textual.geometry import Spacing
from textual.message import Message
from textual.view import FILL, WidgetView
from textual.widgets import Static
from toad.comms_host import CommsHost
from toad.widgets.comms_menu import ScreenOverlayBox
from ui_theme.scheme import (
    BackgroundColour,
    ErrorColour,
    PrimaryColour,
    SurfaceColour,
)

from toad.app_node import ToadNode
from toad.client.connection import CapturedSource, Observing
from toad.client.transfer_forms import (
    ThreadImportForm,
    TransferForm,
    WireExportForm,
)
from toad.client.transfers import (
    CancellableExportProgress,
    Transfer,
    TransferHost,
)
from toad.forms.form_view import InlineFormView
from toad.native_style import (
    AutoHeight,
    CenteredChildren,
    DockedBottom,
    SurfaceBackground,
)
from toad.screens.modal import DismissibleScreen
from toad.widgets.acting_button import (
    ActingButton,
    ConfirmButton,
    Confirms,
    DismissButton,
)


# `Transfer`, its request kinds, `TransferProgress` and `TransferHost` are declared in
# `toad.client.transfers`, the forms in `toad.client.transfer_forms`. Each frontend finds a
# kind's dialog with `TransferForm.for_kind` over its own dialog family.


class Transfers(CommsHost[Observing], TransferHost):
    """Textual's `TransferHost`: a pushed `TransferDialog` returns the composed request
    through dismiss, and `run_worker(..., exclusive=True)` tags the task by the kind's
    declared name so re-opening the same kind supersedes the previous run."""

    def open_transfer(self, kind: type[Transfer]) -> None:
        access = self.coordination_access
        selected = access.selected(access.observation.observed().root)
        self.push_screen(TransferDialog.for_kind(kind)(selected),
                         callback=partial(self.transfer_submitted, selected))

    def start_transfer_task(self, request: Transfer, selected: CapturedSource) -> None:
        self.run_worker(request.execute(self, selected),
                        group=type(request).declared_name, exclusive=True)

    @asynccontextmanager
    async def export_progress(self) -> AsyncIterator[CancellableExportProgress]:
        """An export's counters and its cancel button, over the screen while it runs."""
        progress = WireExportProgressView()
        try:
            await self.mount(progress)
            yield progress
        finally:
            progress.cancel()
            await progress.remove()

    @boundary_decoder
    def transfer_submitted(self, selected: CapturedSource, request: Transfer | None) -> None:
        """Native Screen.dismiss supplies None on cancel; that absence stops here."""
        if request is not None:
            self.start_transfer_task(request, selected)


class TransferPanel(SurfaceBackground, Vertical):
    """One bounded frame; fields may scroll without displacing its actions."""

    native_theme = (NativeDeclaration.of(Styles.border, Keyword("solid"), Variable(PrimaryColour.name)),)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = 72
        self.styles.max_width = Scalar(95, Unit.PERCENT, Unit.WIDTH)
        self.styles.height = FILL
        self.styles.max_height = Scalar(95, Unit.PERCENT, Unit.HEIGHT)
        self.styles.padding = Spacing(1, 2, 1, 2)


class TransferFields(VerticalScroll, can_focus=False):
    """The native scroll viewport retains the actual field widgets and values."""


class TransferActions(DockedBottom, AutoHeight, Horizontal):
    """Submit and Cancel share one row outside the scrolling fields."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.margin = Spacing(1, 0, 0, 0)


class ExportProgress(Static):
    """How much the running export has written."""


class TransferError(Static):
    native_theme = (
        NativeDeclaration.of(Styles.color, Variable(ErrorColour.name)),
    )


class TransferDialog(TransferForm, Confirms, CenteredChildren, DismissibleScreen[Transfer]):
    """Both transfer grammars share their frame, viewport and native dismissal."""

    native_theme = (
        NativeDeclaration.of(Styles.background, Variable(BackgroundColour.name), Percent(40)),
    )

    def __init__(self, selected: CapturedSource) -> None:
        super().__init__()
        self.begin(selected)
        self.form: InlineFormView = InlineFormView.whole(self.state)

    def compose(self) -> ComposeResult:
        with TransferPanel():
            yield Static(self.heading)
            with TransferFields():
                yield self.form
            yield TransferError("")
            with TransferActions():
                yield ConfirmButton(self.submit_label)
                yield DismissButton("Cancel")

    @on(Unmount)
    def close_transfer_form(self) -> None:
        self.close_form()

    def show_error(self, text: str) -> None:
        self.query_one(TransferError).update(text)

    def submit(self, request: Transfer) -> None:
        self.dismiss(request)

    async def confirm(self) -> None:
        self.confirm_request()

class CancelExportButton(ActingButton):
    """Stops the running export."""

    async def act(self) -> None:
        self.query_ancestor(WireExportProgressView).cancel_export()


class WireExportProgressView(
    ScreenOverlayBox,
    CancellableExportProgress,
    WidgetView,
    ToadNode,
    Vertical,
):
    """The export's cancellation capability and a view of its own byte/message counters."""

    layer_name = "wire-export-progress"
    width = Scalar.from_number(64)
    max_width = Scalar(95, Unit.PERCENT, Unit.WIDTH)
    padding = Spacing(1, 2, 1, 2)

    @property
    def paint_background(self) -> Color:
        return self.app.colours.colour(SurfaceColour)

    @dataclass
    class Updated(Message):
        progress: WireExportProgress

    def __init__(self) -> None:
        super().__init__()
        self.last_report = 0.0

    def compose(self) -> ComposeResult:
        yield Static("Exporting messages")
        yield ExportProgress("0 messages · 0 bytes written")
        yield CancelExportButton("Cancel export")

    def advanced(self, progress: WireExportProgress) -> None:
        now = monotonic()
        if now - self.last_report >= 0.1:
            self.last_report = now
            self.post_message(self.Updated(progress))

    @on(Updated)
    def update_progress(self, event: Updated) -> None:
        progress = event.progress
        self.query_one(ExportProgress).update(
            f"{progress.messages_written:,} messages · {progress.bytes_written:,} bytes written")

    def cancel_export(self) -> None:
        self.cancel()
        button = self.query_one(CancelExportButton)
        button.label = "Cancelling…"
        button.disabled = True

    @on(Unmount)
    def on_unmount(self) -> None:
        self.cancel()


class WireExportDialog(WireExportForm, TransferDialog):
    """Export's shared draft in a Textual dialog."""


class ThreadImportDialog(ThreadImportForm, TransferDialog):
    """Import's shared draft in a Textual dialog."""
