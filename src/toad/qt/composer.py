"""The conversation composer on Qt: Textual's message prompt drawn natively. What it offers
after an @ or a /, what accepting an offer writes, and where a typed message goes all come
from the shared owners (MentionCompletion, SlashCommandResults over the CommandCatalog,
BusSubmissions); this module draws them and reads the keys."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass, replace
from pathlib import Path

import shiboken6

from metaclass_registry.declared_family import DeclaredFamily
from agent_comms.messaging.message_files import FileUpload
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QPainter,
    QTextCursor,
)
from pyqt_reactive.widgets.shared.styled_text_layout import Segment, StyledTextLayout
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from toad.client.composer_host import ComposerHost

from toad.client.bus_submission import BusSubmissions
from toad.client.composer_pool import ComposerDraft, ComposerPoolHost
from toad.client.message_files import (
    AttachedFileChip,
    MessagePromptComposer,
)
from toad.client.prompt_composer import (
    SEND_PRIMARY_ACTION,
    ComposerPrimaryAction,
    ComposerPrimaryView,
    PromptComposer,
    PromptSettingEffects,
)
from toad.client.condensed_path import home_relative
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from toad.qt.composer_editor import DraftComposer, Offer
from ui_theme.scheme import ForegroundColour
from toad.prompt_actions import (
    AttachFileAction,
    SubmitAction,
    SubmitInputAction,
    SubmitNowAction,
)
from toad.qt.lines import QtLineRenderer
from toad.qt.queue_ui import QtDeliveryControls, QtQueueHint, QtQueueInspection, QtQueueSummary, RowReveal
from toad.qt.prompt_stack import QtInfoBar
from toad.slash_command import SlashCommand
from toad.slash_command_results import CommandMatch, SlashCommandResults
from toad.qt.metrics import UiGap, delete_layout_widgets
from toad.qt.qt_types import hbox, single_shot_timer
from toad.qt.tap_flash import QtPushButton


@dataclass(frozen=True)
class CommandOffer(Offer):
    """A slash command: accepting it starts the message with the command, as Textual's
    SlashComplete inserts it."""

    match: CommandMatch

    @property
    def layout(self) -> StyledTextLayout:
        return StyledTextLayout(
            name=Segment(self.offer_label),
            detail_line=self.offer_detail,
            multiline=True,
        )

    def accept(self, composer: Composer) -> None:
        composer.editor.setPlainText(f"{self.match.command.command} ")
        composer.editor.editing_mode.move_to_end(composer.editor)

    @property
    def offer_label(self) -> str:
        return self.match.command.command

    @property
    def offer_detail(self) -> str:
        return self.match.command.help


class DeferredFilePickers(
    DeclaredFamily,
    affix="DeferredFilePickers",
    discovery_package="toad.qt.file_pickers",
):
    """Qt file-dialog, path-search, and image-compression helpers loaded on first attach
    or ``@`` path search so ``pathspec`` and project directory walkers stay off cold start."""

    @classmethod
    @abstractmethod
    def compress_image(cls, name: str, mime_type: str, content: bytes) -> tuple[str, str, bytes] | None: ...

    @classmethod
    @abstractmethod
    def open_file_dialog(cls, parent: QWidget, composer, *, directory: Path) -> None: ...

    @classmethod
    @abstractmethod
    def open_path_search(cls, parent: QWidget, composer, directory: Path, run_operation) -> None: ...

    @classmethod
    def active(cls) -> type[DeferredFilePickers]:
        return next(iter(cls.members_with(cls)))


class QtPrimaryActionButton(ComposerPrimaryView, QtPushButton, metaclass=PyQtWidgetMeta):
    """Native primary-action label and geometric Stop icon."""

    def paint_plain(self) -> None:
        """The native label needs no extra painted icon."""

    def show_stop(self, glyph: str, title: str) -> None:
        del glyph
        self.show_primary("", title)
        self._paint_primary_overlay = self.paint_stop_square

    def show_primary(self, glyph: str, title: str) -> None:
        self.setText(glyph)
        self.setToolTip(title)
        self.setAccessibleName(title)
        self._paint_primary_overlay = self.paint_plain

    def __init__(self, renderer: QtLineRenderer, parent: QWidget | None = None) -> None:
        super().__init__(SEND_PRIMARY_ACTION.glyph, parent)
        self._renderer = renderer
        self._paint_primary_overlay = self.paint_plain

    def set_primary_action(self, action: ComposerPrimaryAction) -> None:
        action.present(self)
        self.update()

    def paint_stop_square(self) -> None:
        """Draw a crisp, theme-foreground rounded square mathematically centered on the button."""
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            if self._tap_flashing:
                bg, _ink = self.tap_flash_colours()
                colour = bg
            else:
                colour = QColor(self._renderer.theme(ForegroundColour))
            painter.setBrush(colour)
            bounds = QRectF(self.rect())
            side = max(6.0, round(min(bounds.width(), bounds.height()) * 0.36))
            center = bounds.center()
            square = QRectF(center.x() - side / 2.0, center.y() - side / 2.0, side, side)
            radius = max(1.5, side * 0.18)
            painter.drawRoundedRect(square, radius, radius)
        finally:
            painter.end()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        super().paintEvent(event)
        self._paint_primary_overlay()


class Composer(PromptSettingEffects, DraftComposer, PromptComposer, metaclass=PyQtWidgetMeta):
    """A conversation's composer, Textual's prompt drawn natively: the draft's offer list
    and framed ``❯`` editor, with the queue summary and delivery controls over the frame,
    then its info bar and what is still submitting, the last send's failure and your last
    message's delivery.

    `PromptComposer` (Textual's `Prompt`) owns the submission owner, queue answers, glyph and
    draft rejoin; message composers add `MessagePromptComposer`. This class makes the Qt calls.
    Enter sends (`SubmitAction`), as in the TUI. A touch keyboard's Enter is committed as a
    newline in a multi-line field, so the frame also carries a `SubmitAction.title` button whose
    tap runs `submit`: one send path, two triggers. The shared action families bind to it
    through `SubmitsContract` + `DismissibleContract`."""

    host: ComposerHost

    def __init__(self, host: ComposerHost, renderer: QtLineRenderer, placeholder: str) -> None:
        self.commands: list[SlashCommand] = []
        self.ranking = SlashCommandResults(case_sensitive=False)
        super().__init__(host, renderer, placeholder)
        self.sync_primary_action(force=True)
        self.sync_queue()

    def compose_delivery(self, layout: QVBoxLayout) -> None:
        """The info bar under the frame, and over it the queue summary and the delivery
        controls, in Textual's compose order (`widgets/prompt.py` `Prompt.compose`); Send
        docked in the frame."""
        self.info_bar = QtInfoBar(self.host, self.renderer, self)
        # Textual's QueueSummary + DeliveryControls, reading the shared submissions owner.
        self.submitting = QtQueueSummary(self)
        self.submitting.setObjectName("composer-queue")
        self.delivery_controls = QtDeliveryControls(self)
        self.delivery_controls.setObjectName("composer-delivery")
        for line in (self.submitting, self.delivery_controls):
            line.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # Textual's `QueueHint`: the info bar's held count while the delivery preview is off,
        # before the status line as Textual composes it.
        self.held = QtQueueHint(self)
        self.info_bar.layout().insertWidget(self.info_bar.layout().indexOf(self.info_bar.status), self.held)
        self._last_primary_action: ComposerPrimaryAction | None = None
        self.send_button = QtPrimaryActionButton(self.renderer, self.button_box)
        self.send_button.set_primary_action(SEND_PRIMARY_ACTION)
        self.send_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # tapping keeps the keyboard up
        self.send_button.clicked.connect(self._trigger_primary_action)
        self.editor.textChanged.connect(self.sync_primary_action)
        self._sync_queue_timer = single_shot_timer(self._sync_queue, parent=self)
        self._last_queue_state: tuple[str, bool, str] | None = None
        self.add_box_button(self.send_button)
        layout.insertWidget(layout.indexOf(self.frame_row), self.submitting)
        layout.insertWidget(layout.indexOf(self.frame_row), self.delivery_controls)
        layout.insertWidget(layout.indexOf(self.frame_row) + 1, self.info_bar)

    @property
    def submissions(self) -> BusSubmissions:
        return self.host.submissions

    def _trigger_primary_action(self) -> None:
        self.primary_action.trigger(self)

    def _apply_primary_button_style(self, action: ComposerPrimaryAction) -> None:
        self.send_button.set_primary_action(action)
        pad_x, radius = self._button_metrics
        self.renderer.apply_sheet(
            self.send_button,
            f"QPushButton {{ padding: 0px {pad_x}px; border-radius: {radius}px; }}",
        )

    def sync_primary_action(self, *, force: bool = False) -> None:
        """Keep the primary frame button synced between Send (➤) and Stop (centered square)."""
        action = self.primary_action
        if not force and action is self._last_primary_action:
            return
        self._last_primary_action = action
        self._apply_primary_button_style(action)

    def fit_buttons(self) -> None:
        super().fit_buttons()
        if self._last_primary_action is not None:
            self._apply_primary_button_style(self._last_primary_action)

    def paint_colours(self) -> None:
        super().paint_colours()
        if self._last_primary_action is not None:
            self._apply_primary_button_style(self._last_primary_action)

    def area_sheet(self) -> str:
        """The area, and the band its delivery and queue lines sit on: the shared composer's
        tones (Textual paints the same ones through TonePaint)."""
        queue = self.renderer.theme(self.queue_tone)
        return f"{super().area_sheet()} #composer-queue, #composer-delivery {{ background: {queue} }}"

    def refresh_editing_mode(self) -> None:
        super().refresh_editing_mode()
        RowReveal.toggle(self.delivery_controls, self.shows_delivery_controls, self)

    @property
    def offers_send_now(self) -> bool:
        """Textual's `SubmitNowAction.available`: the editor takes text (vim Normal does not)
        with no offer list open (`PromptTextArea.submission_allowed`), and the shared answer."""
        return (self.editor.editing_mode.accepts_text and not self.offers.isVisible()
                and super().offers_send_now)

    def show_status(self, status) -> None:
        self.info_bar.status.present_status(status)

    # Offers

    def set_commands(self, commands: list[SlashCommand]) -> None:
        self.commands = commands
        self.refresh_offers()

    def typing_command(self) -> bool:
        """The message is still its first word and that word starts a command, as Textual's
        slash completion opens on a leading /."""
        text = self.text
        return text.startswith("/") and not any(character.isspace() for character in text)

    def offer_at(self, cursor: QTextCursor) -> None:
        """A leading / offers the conversation's commands; anything else, the draft's mentions."""
        if self.typing_command():
            if not self.commands:
                self.host.update_slash_commands()
            self.offers.show_offers("Slash commands", tuple(
                CommandOffer(match) for match in self.ranking.ranked(self.text, self.commands)))
        else:
            super().offer_at(cursor)

    # Sending

    def send(self, action: SubmitInputAction = SubmitAction()) -> None:
        """Hand what is typed to the view with the action that sends it; the action owns
        the event it becomes, as Textual's `SubmitInputAction.submission_event` does. No Qt
        view runs a shell, so typed input is never a shell command."""
        text = self.text
        self.editor.clear()
        self.dismissed_text = ""
        self.failure.hide()
        self.host.take_input(action.submission_event(text, False, self.take_files()))
        # The view listed the message in that call: draw its preview row with the cleared
        # editor, in one frame, rather than on the next turn.
        if self.queue_sync_pending:
            self._sync_queue()

    def submit(self) -> None:
        """What `SubmitAction` (Enter) calls: an empty prompt sends nothing."""
        if self.text.strip():
            self.send(SubmitAction())

    def submit_now(self) -> None:
        """What `SubmitNowAction` (Ctrl+Enter, Ctrl+Y) calls: the typed text, or with an
        empty prompt the held queue, is sent ahead (`UserInputSubmitted(immediate=True)`;
        the backend's `QueueNowInputSubmission` flushes an empty immediate submit)."""
        if self.offers_send_now:
            self.send(SubmitNowAction())

    queue_sync_pending: bool = False

    def sync_queue(self) -> None:
        """The queue summary, the delivery controls and the held count from the shared
        submissions, as Textual's ``Prompt.sync_queue`` shows them; once per event-loop turn,
        however many changes the turn reports (a send publishes several, and every
        notification read reports the queue again)."""
        if not self.queue_sync_pending:
            self.queue_sync_pending = True
            self._sync_queue_timer.start()

    def _sync_queue(self) -> None:
        self.queue_sync_pending = False
        state = (self.queue_summary, self.shows_delivery_controls, self.queue_hint)
        if state == self._last_queue_state:
            return
        self._last_queue_state = state
        summary, controls, hint = state
        self.submitting.refresh(summary)
        RowReveal.toggle(self.delivery_controls, controls, self)
        self.held.refresh(hint)
        self.info_bar.sync_visibility()

    def open_queue_menu(self) -> None:
        """Textual's ``Conversation.open_queue_menu`` pushes the ``QueueInspection``
        screen; Qt opens the same shape as a modal dialog over the composer. The
        inspection reads ``queue_evidence`` from the shared submissions owner — if
        that isn't wired yet (Qt still on base ``BusSubmissions``), the dialog says
        so instead of crashing."""
        submissions = self.host.submissions
        dialog = QtQueueInspection(submissions, self.renderer, parent=self)
        dialog.open()

    def hold(self, reason: str) -> None:
        """A read-only view holds compose and says why; an empty reason opens it."""
        self.editor.setReadOnly(bool(reason))
        self.editor.setToolTip(reason)

    def labelled(self, label: str) -> None:
        """The view's label changed; a channel's composer keeps the placeholder its kind gave it."""

    # ---- RebindableComposer: freeze draft on detach and rebind to another tab ----

    def pool_alive(self) -> bool:
        return shiboken6.isValid(self)

    def capture_composer_draft(self) -> ComposerDraft:
        self.offers.show_offers("", ())
        return ComposerDraft(
            text=self.editor.toPlainText(),
            cursor_offset=self.editor.textCursor().position(),
            placeholder=self.given_placeholder,
            read_only_reason=self.editor.toolTip() if self.editor.isReadOnly() else "",
            failure_text=self.failure.text() if not self.failure.isHidden() else "",
            mention_candidates=self.mention_candidates,
            commands=tuple(self.commands),
            dismissed_text=self.dismissed_text,
        )

    def rebind_toolkit_conversation(self, host: ComposerPoolHost, draft: ComposerDraft) -> None:
        self.host = host
        self.info_bar.configuration_scope = host
        self.info_bar.status.configuration_scope = host
        self._last_queue_state = None
        self.given_placeholder = draft.placeholder or host.composer_placeholder
        self.mention_candidates = draft.mention_candidates
        self.commands = list(draft.commands)
        self.dismissed_text = draft.dismissed_text
        self.offers.show_offers("", ())
        self.editor.blockSignals(True)
        try:
            self.editor.setPlainText(draft.text)
            cursor = self.editor.textCursor()
            cursor.setPosition(min(draft.cursor_offset, len(draft.text)))
            self.editor.setTextCursor(cursor)
        finally:
            self.editor.blockSignals(False)
        if draft.failure_text:
            self.show_failure(draft.failure_text)
        else:
            self.failure.setText("")
            self.failure.hide()
        self.place_input_box()
        self.sync_primary_action(force=True)

    def after_rebind_conversation(self) -> None:
        self.fit_height()

    action_methods = (
        *DraftComposer.action_methods,
        (SubmitNowAction, submit_now),
    )


class QtAttachedFileChip(AttachedFileChip, QtPushButton):
    """An attached file as a button over the editor; tapping it takes the file off."""

    def __init__(self, composer: QtMessageComposer, position: int) -> None:
        super().__init__(composer.attached_chips_host)
        self.show_file(composer, position)
        self.setText(f"{self.caption}  ✕")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip("Remove this file")
        self.clicked.connect(self.take_off)


class QtCompressImagesButton(QtPushButton):
    """One-tap button over the composer to shrink attached images before sending."""

    def __init__(self, composer: QtMessageComposer) -> None:
        super().__init__(composer.attached_row)
        self.bind_compression(composer)
        self.setText(self.compress_caption)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip("Downscale and JPEG-compress attached images")
        self.clicked.connect(self.compress_images)


    composer: MessagePromptComposer

    def bind_compression(self, composer: MessagePromptComposer) -> None:
        self.composer = composer

    @property
    def compress_caption(self) -> str:
        count = self.composer.compressible_image_count
        return "Compress image" if count == 1 else f"Compress {count} images"

    def compress_images(self) -> None:
        self.composer.compress_attached_images()


class QtMessageComposer(MessagePromptComposer, Composer):
    """A bus message's composer on Qt: the shared message composer, an Attach button beside
    Send, the attached files as scrollable chips with an image-compression control over the
    editor, and Qt's two pickers."""

    action_methods = (*Composer.action_methods, (AttachFileAction, MessagePromptComposer.attach_file))

    def __init__(self, host: ComposerHost, renderer: QtLineRenderer, placeholder: str) -> None:
        super().__init__(host, renderer, placeholder)
        self.attach_button = QtPushButton(AttachFileAction.glyph, self.button_box)
        self.attach_button.setToolTip(AttachFileAction.title)
        self.attach_button.setAccessibleName(AttachFileAction.title)
        self.attach_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)  # tapping keeps the keyboard up
        self.attach_button.clicked.connect(self.attach_file)
        self.add_box_button(self.attach_button)
        self.attached_row = QWidget(self)
        row_layout = hbox(self.attached_row, margins=(UiGap.frame, 0, UiGap.frame, 0), spacing=UiGap.tight)
        self.attached_scroll = QScrollArea(self.attached_row)
        self.attached_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.attached_scroll.setWidgetResizable(True)
        self.attached_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.attached_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.attached_scroll.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.attached_chips_host = QWidget(self.attached_scroll)
        self.attached_chips = QHBoxLayout(self.attached_chips_host)
        self.attached_chips.setContentsMargins(0, 0, 0, 0)
        self.attached_chips.setSpacing(UiGap.tight)
        self.attached_chips.setAlignment(Qt.AlignmentFlag.AlignLeft)
        self.attached_scroll.setWidget(self.attached_chips_host)
        self.compress_button: QtCompressImagesButton | None = None
        row_layout.addWidget(self.attached_scroll, 1)
        layout = self.layout()
        layout.insertWidget(layout.indexOf(self.frame_row), self.attached_row)
        self.attached_row.hide()

    def submit(self) -> None:
        """Allow sending attached files with or without accompanying text."""
        if self.text.strip() or self.attached_files:
            self.send(SubmitAction())

    def attach_pasted_png(self, data: bytes) -> None:
        """Attach a pasted PNG directly through the shared `MessagePromptComposer` owner."""
        self.attach_png_bytes(data)

    def compress_image(self, upload: FileUpload) -> FileUpload | None:
        compressed = DeferredFilePickers.active().compress_image(
            upload.name, upload.mime_type, upload.content
        )
        if compressed is None:
            return None
        new_name, new_mime, new_bytes = compressed
        return FileUpload.of(new_name, new_mime, new_bytes)

    def show_compression_summary(self, text: str) -> None:
        self.host.app.show_info(text)

    def _active_project_dir(self) -> Path:
        return (self.host.view_project() or self.host.app.project_dir).path

    def pick_in_window(self) -> None:
        DeferredFilePickers.active().open_file_dialog(self, self, directory=self._active_project_dir())

    def pick_by_path_search(self) -> None:
        DeferredFilePickers.active().open_path_search(
            self, self, self._active_project_dir(), self.host.app.run_operation
        )

    def show_files_offered(self) -> None:
        self.attach_button.setVisible(self.takes_files)

    def show_attached(self) -> None:
        delete_layout_widgets(self.attached_chips)
        row_layout = self.attached_row.layout()
        if self.compress_button is not None:
            row_layout.removeWidget(self.compress_button)
            self.compress_button.hide()
            self.compress_button.deleteLater()
            self.compress_button = None
        chip_height = 0
        for position in range(len(self.attached_files)):
            chip = QtAttachedFileChip(self, position)
            chip_height = max(chip_height, chip.sizeHint().height())
            self.attached_chips.addWidget(chip)
        if self.has_compressible_images:
            self.compress_button = QtCompressImagesButton(self)
            chip_height = max(chip_height, self.compress_button.sizeHint().height())
            row_layout.addWidget(self.compress_button, 0)
        if chip_height > 0:
            self.attached_scroll.setFixedHeight(chip_height + 2)
        self.attached_row.setVisible(bool(self.attached_files))
        self.sync_primary_action()


class ChannelComposer(QtMessageComposer):
    """A channel's composer, which offers its members after an @."""


class MessageComposer(QtMessageComposer):
    """A direct message's composer: it names its peer, as Textual's MessagePrompt does."""

    def __init__(self, host: ComposerHost, renderer: QtLineRenderer) -> None:
        self.label = ""
        super().__init__(host, renderer, "")

    def labelled(self, label: str) -> None:
        self.label = label
        self.editor.setPlaceholderText(self.input_placeholder())

    def input_placeholder(self) -> str:
        """Textual's `MessagePrompt`: the peer it messages."""
        return f"Message {self.label or 'thread'}"

    def capture_composer_draft(self) -> ComposerDraft:
        return replace(super().capture_composer_draft(), label=self.label)

    def rebind_conversation(self, host: ComposerPoolHost, draft: ComposerDraft) -> None:
        super().rebind_conversation(host, draft)
        self.labelled(draft.label)


class ProjectComposer(Composer):
    """Textual's `Prompt`: input waits on the agent; the info bar shows `PromptPath`."""

    def __init__(self, host: ComposerHost, renderer: QtLineRenderer, placeholder: str = "") -> None:
        super().__init__(host, renderer, placeholder)
        self.info_bar.show_path(home_relative(str(host.project_path.path)))

    def input_placeholder(self) -> str:
        """Textual's `Prompt`: the kind's own placeholder, else `ui.input.placeholder`."""
        return self.given_placeholder or self.settings.ui.input.placeholder

    def rebind_conversation(self, host: ComposerPoolHost, draft: ComposerDraft) -> None:
        super().rebind_conversation(host, draft)
        self.info_bar.show_path(home_relative(str(host.project_path.path)))


class MailboxComposer(MessageComposer, ProjectComposer):
    """A CLI thread's composer, Textual's `MailboxPrompt(MessagePrompt)`, with its project path."""
