"""Qt composer text editor, draft composer base, and completion offer list."""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import islice
from math import ceil
from typing import ClassVar

import shiboken6
from PySide6.QtCore import (
    QBuffer,
    QEvent,
    QIODevice,
    QMimeData,
    QPoint,
    QRectF,
    Qt,
    QTimer,
    Slot,
)
from PySide6.QtGui import (
    QFont,
    QGuiApplication,
    QImage,
    QKeyEvent,
    QPalette,
    QTextCharFormat,
    QTextCursor,
    QTextLayout,
    QTransform,
)
from toad.client.host import Severity
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from agent_comms.messaging.mentions import MentionCandidate
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.fitted_text import WrappedText
from pyqt_reactive.widgets.shared.list_item_delegate import (
    LAYOUT_ROLE,
    MultilinePreviewItemDelegate,
)
from pyqt_reactive.widgets.shared.styled_text_layout import Segment, StyledTextLayout
from textual.cursor_shape import SteadyBlock
from textual.document._document import Document, DocumentBase, Location, Selection
from toad.client import platform as toad_platform
from toad.client.application import ClientApplication
from toad.client.composer_host import DraftComposerHost
from toad.client.line_blocks import FailureRole, LineRole
from toad.client.mention_completion import MentionCompletion, MentionEditor
from toad.client.prompt_composer import ComposerOffer, InputBox
from toad.clipboard_image import save_clipboard_png
from toad.qt.qt_types import visible_layout_widgets
from toad.key_mode_editing import KeyModeEditing, StandardEditing
from toad.neovim_editing import NeovimEditing, NeovimEditorSurface
from toad.prompt_actions import (
    MessageAction,
    NewlineAction,
    PasteClipboardAction,
    PromptAction,
    SubmitAction,
)
from toad.qt.hints import QtFocusHintSource
from toad.qt.lines import QtLineRenderer
from pyqt_reactive.widgets.layout_metrics import UiGap
from toad.qt.prompt_stack import QtEditingModeBadge
from toad.qt.qt_types import as_qimage, populate_list_widget, single_shot_timer, vbox
from toad.widget_actions import DeclaredWidgetActions, DismissAction
from toad.widget_contracts import (
    DismissibleContract,
    OpensSelectedContract,
    SelectsContract,
)
from ui_theme.scheme import MutedColour, PrimaryColour, SecondaryColour


_QT_MODIFIER_KEYS = frozenset({
    Qt.Key.Key_Shift,
    Qt.Key.Key_Control,
    Qt.Key.Key_Alt,
    Qt.Key.Key_Meta,
    Qt.Key.Key_AltGr,
    Qt.Key.Key_CapsLock,
    Qt.Key.Key_NumLock,
    Qt.Key.Key_ScrollLock,
})


_QT_SPECIAL_KEYS: dict[int, str] = {
    Qt.Key.Key_Escape: "escape",
    Qt.Key.Key_Return: "enter",
    Qt.Key.Key_Enter: "enter",
    Qt.Key.Key_Backspace: "backspace",
    Qt.Key.Key_Delete: "delete",
    Qt.Key.Key_Tab: "tab",
    Qt.Key.Key_Backtab: "shift+tab",
    Qt.Key.Key_Left: "left",
    Qt.Key.Key_Right: "right",
    Qt.Key.Key_Up: "up",
    Qt.Key.Key_Down: "down",
    Qt.Key.Key_Home: "home",
    Qt.Key.Key_End: "end",
    Qt.Key.Key_PageUp: "pageup",
    Qt.Key.Key_PageDown: "pagedown",
    Qt.Key.Key_Insert: "insert",
    Qt.Key.Key_Space: "space",
    **{getattr(Qt.Key, f"Key_F{n}"): f"f{n}" for n in range(1, 13)},
}


def _qt_key_to_input(event: QKeyEvent) -> tuple[str, str] | None:
    """Translate one Qt `QKeyEvent` into `(key_name, character)` for `NeovimEditing.input_code`."""
    key = event.key()
    if key in _QT_MODIFIER_KEYS:
        return None
    mods = event.modifiers()
    ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
    alt = bool(mods & Qt.KeyboardModifier.AltModifier)
    meta = bool(mods & Qt.KeyboardModifier.MetaModifier)
    shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
    text = event.text()

    if key in _QT_SPECIAL_KEYS:
        base = _QT_SPECIAL_KEYS[key]
        parts: list[str] = []
        if ctrl:
            parts.append("ctrl")
        if alt:
            parts.append("alt")
        if meta:
            parts.append("meta")
        if shift and not base.startswith("shift+") and base != "space":
            parts.append("shift")
        parts.append(base)
        if not (ctrl or alt or meta) and base == "space":
            return ("space", " ")
        return ("+".join(parts), "")

    if not (ctrl or alt or meta) and text and text.isprintable():
        return (text, text)

    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        char = chr(ord("a") + (key - Qt.Key.Key_A))
        parts = []
        if ctrl:
            parts.append("ctrl")
        if alt:
            parts.append("alt")
        if meta:
            parts.append("meta")
        if shift:
            parts.append("shift")
        parts.append(char)
        return ("+".join(parts), char.upper() if shift and not (ctrl or alt or meta) else char)

    if 0x20 <= key <= 0x7E:
        char = chr(key)
        parts = []
        if ctrl:
            parts.append("ctrl")
        if alt:
            parts.append("alt")
        if meta:
            parts.append("meta")
        parts.append(char)
        return ("+".join(parts), char)

    return None


def _bind_composer_shortcuts(composer: DraftComposer):
    """One `QShortcut` per composer action on the editor, answering the action's keys in
    the current key mode and keymap (`ActionKeys`) and running the composer's own method
    while the editor (or a child) has focus. Textual reaches these methods through its own
    PromptTextArea action system — the keys live in one place. The method is looked up on
    the composer, so a kind's override answers the key (a message composer's Enter sends
    attached files with no text, as its Send button does).

    `SubmitAction` checks `composer.editor.submission_allowed` so Enter in Vim Normal/Visual/
    Command mode reaches the real embedded Neovim buffer instead of submitting."""
    return [
        composer.app.action_keys.bind(
            composer.editor,
            action_cls(),
            getattr(composer, method.__name__),
            context=action_cls.composer_shortcut_context(composer),
        )
        for action_cls, method in composer.action_methods
    ]


class Offer(ComposerOffer):
    """One row of the list over the composer and what tapping it writes."""

    @property
    def layout(self) -> StyledTextLayout:
        return StyledTextLayout(name=Segment(self.offer_label))

    @abstractmethod
    def accept(self, composer: DraftComposer) -> None: ...


@dataclass(frozen=True)
class MentionOffer(Offer):
    """A thread to mention at the cursor."""

    completion: MentionCompletion
    candidate: MentionCandidate

    def accept(self, composer: DraftComposer) -> None:
        self.completion.accept(composer, self.candidate.name)

    @property
    def offer_label(self) -> str:
        return MentionCompletion.label(self.candidate)


class OfferList(QListWidget, SelectsContract, OpensSelectedContract):
    """The offers for what the cursor is typing, over the editor; hidden when there are none."""

    rows = 7

    def __init__(self, composer: DraftComposer) -> None:
        super().__init__()
        self.composer = composer
        self.offers: tuple[Offer, ...] = ()
        composer.renderer.themed(self, self.paint_colours)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.itemClicked.connect(self.take_item)
        self.hide()

    def paint_colours(self) -> None:
        """Offer lines in the current scheme's text colours."""
        scheme = self.composer.app.theme.color_scheme
        previous = self.itemDelegate()
        self.setItemDelegate(MultilinePreviewItemDelegate(
            scheme.to_qcolor(scheme.text_primary), scheme.to_qcolor(scheme.text_secondary),
            scheme.to_qcolor(scheme.selection_text), self))
        if previous is not None:
            previous.deleteLater()

    def select(self) -> None:
        """Move the cursor to the first offer; a Selects consumer uses this to choose."""
        if self.count():
            self.setCurrentRow(0)

    def open_selected(self) -> None:
        """Commit the row the cursor is on, the same way accept_current does."""
        self.accept_current()

    def fit_offer_height(self) -> None:
        self.setFixedHeight(
            self.sizeHintForRow(0) * min(self.rows, len(self.offers)) + 4 if self.offers else 0
        )

    def show_offers(self, title: str, offers: tuple[Offer, ...]) -> None:
        if offers == self.offers:
            return
        self.offers = offers
        populate_list_widget(
            self,
            (("", offer.layout, "") for offer in offers),
            role=LAYOUT_ROLE,
        )
        self.setToolTip(title)
        self.fit_offer_height()
        self.setVisible(bool(offers))

    def step(self, rows: int) -> None:
        self.setCurrentRow((self.currentRow() + rows) % self.count())

    def accept_current(self) -> None:
        self.offers[self.currentRow()].accept(self.composer)

    def take_item(self, item: QListWidgetItem) -> None:
        self.offers[self.row(item)].accept(self.composer)
        self.composer.editor.setFocus()


class ComposerEditor(QPlainTextEdit, NeovimEditorSurface, QtFocusHintSource):
    """The message being typed, backed by real embedded Neovim (`NeovimEditing`) when a modal
    key mode is active, or native `QPlainTextEdit` in `Standard` mode. Enter and Ctrl+Enter
    send when text entry is active, Shift+Enter starts a line; while offers are shown, Up and
    Down move through them and Enter or Tab takes one, Escape hides them. Escape with no offers
    visible routes through Neovim (exiting Insert/Visual/Command to Normal, and firing
    `StandardEditingAction` from idle Normal to focus the conversation window)."""

    def last_line_width(self) -> int:
        """The final visual line's occupied right edge, from Qt's own text layout."""
        document = self.document()
        block = document.lastBlock()
        document.documentLayout().blockBoundingRect(block)
        layout = block.layout()
        return ceil(layout.lineAt(layout.lineCount() - 1).naturalTextRect().right())

    def __init__(self, composer: DraftComposer) -> None:
        super().__init__()
        self.composer = composer
        self._engine_document: DocumentBase = Document("")
        self._cursor_location: Location = (0, 0)
        self._syncing_from_engine = False
        self._editing_mode: KeyModeEditing = StandardEditing()
        self._attached_mode: KeyModeEditing | None = None
        self._engine_regions: tuple[Selection, ...] = ()
        self._neovim_paint_timer = single_shot_timer(self._run_neovim_paint, parent=self)
        self._pending_paint_owner: NeovimEditing | None = None
        self.setTabChangesFocus(False)
        # Android soft-keyboard wiring: without these the tap registers but the IME
        # never raises, so the user sees a composer they can't type into. Desktop Qt
        # raises the OS keyboard implicitly on focus; Android Qt doesn't — the editor
        # has to opt in explicitly. Three pieces: (1) ClickFocus on Android (StrongFocus
        # on desktop) so a tap takes keyboard focus without QStackedWidget tab switches
        # auto-selecting the input box, (2) WA_InputMethodEnabled so the IME considers
        # the widget, (3) mousePressEvent/MouseFocusReason explicitly requests IME show.
        self.setFocusPolicy(
            Qt.FocusPolicy.StrongFocus
            if toad_platform.host.auto_focus_composer
            else Qt.FocusPolicy.ClickFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_InputMethodEnabled, True)
        self.destroyed.connect(self._close_attached_mode)
        self.follow_key_mode()

    @property
    def app(self):
        return self.composer.app

    @property
    def prompt(self):
        return self.composer

    @property
    def submission_allowed(self) -> bool:
        return self._editing_mode.accepts_text and not self.composer.offers.isVisible()

    def visual_line_count(self) -> int:
        """Lines Qt actually laid out, including soft wraps inside one text block."""
        return max(1, ceil(self.document().size().height()))

    def line_height(self) -> int:
        """One line's height in the document's font, as Qt lays out a line of it: what a line
        not typed yet will take. A typed line can be taller (a fallback font for Japanese, an
        emoji), so a typed line's height is read from the layout, never from this."""
        layout = QTextLayout("x", self.document().defaultFont())
        layout.beginLayout()
        line = layout.createLine()
        layout.endLayout()
        return ceil(line.height())

    def laid_out_line_heights(self) -> Iterator[float]:
        """Each line the document has laid out, in order, soft wraps included."""
        block = self.document().firstBlock()
        while block.isValid():
            layout = block.layout()
            for index in range(layout.lineCount()):
                yield layout.lineAt(index).height()
            block = block.next()

    def document_margin(self) -> int:
        return round(self.document().documentMargin())

    def height_for(self, lines: int) -> int:
        """This editor's height showing its first `lines` lines with no scroll range: each line
        as laid out but never shorter than `line_height`, so a taller fallback-font line is held
        and a shorter one (Arabic) never shrinks the box as it is typed; a line not typed yet at
        `line_height`; then the document's margins, the
        widget's own frame, and the one pixel QPlainTextEdit asks for, since it keeps a scroll
        range until its viewport is strictly taller than its lines and margin. A box one pixel
        short has a range a touch drag moves its text along."""
        floor = self.line_height()
        typed = tuple(max(height, floor) for height in islice(self.laid_out_line_heights(), lines))
        laid_out = ceil(sum(typed)) + floor * (lines - len(typed))
        return laid_out + 2 * self.document_margin() + 2 * self.frameWidth() + 1

    def _close_attached_mode(self, *_args) -> None:
        previous = self._attached_mode
        self._attached_mode = None
        if previous is None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if not loop.is_closed():
            loop.create_task(previous.close())

    def _ensure_mode_attached(self) -> None:
        if not shiboken6.isValid(self) or self._attached_mode is self._editing_mode:
            return
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        self._engine_document = Document(self.toPlainText())
        self._cursor_location = self._qt_cursor_location()
        self._attached_mode = self._editing_mode
        self._editing_mode.attach_surface(self)

    @property
    def allows_application_commands(self) -> bool:
        """Whether a workspace key is the application's here: the modal editor's command entry."""
        return self._editing_mode.allows_application_commands

    def follow_key_mode(self) -> None:
        """Modal input follows `ui.key_mode`, the setting Textual's prompt reads: a modal key
        mode (`VimNormal`, `VimInsert`, `VimVisual`) embeds a real Neovim buffer session on
        `QtToadApp.neovim`; `Standard` uses native `QPlainTextEdit` editing."""
        engine = KeyModeEditing.of(self.composer.settings.ui.key_mode)
        if type(self._editing_mode) is engine and self._attached_mode is self._editing_mode:
            self.sync_cursor_shape()
            return
        self._close_attached_mode()
        self._editing_mode = engine()
        self._engine_regions = ()
        self.setExtraSelections([])
        self._ensure_mode_attached()
        self.sync_cursor_shape()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._ensure_mode_attached()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        if self._attached_mode is self._editing_mode:
            self._editing_mode.resize(self)

    def sync_cursor_shape(self) -> None:
        """Block cursor when the active editing mode reports `SteadyBlock`, beam otherwise."""
        metrics = self.fontMetrics()
        block = self._editing_mode.cursor_shape == SteadyBlock()
        self.setOverwriteMode(block)
        self.setCursorWidth(
            max(6, metrics.averageCharWidth())
            if block
            else max(1, round(metrics.lineSpacing() * 0.12))
        )

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self.sync_cursor_shape()

    @property
    def editing_mode(self) -> KeyModeEditing:
        """What the info bar's badge and composer actions read: the real `KeyMode` owner."""
        return self._editing_mode

    # ---- NeovimEditorSurface implementation on QPlainTextEdit ----

    @property
    def neovim_document(self) -> DocumentBase:
        return self._engine_document

    def set_neovim_document(self, document: DocumentBase) -> None:
        self._engine_document = document

    def _qt_cursor_location(self) -> Location:
        cursor = self.textCursor()
        return (cursor.blockNumber(), cursor.positionInBlock())

    def _qt_selection(self) -> Selection:
        cursor = self.textCursor()
        if not cursor.hasSelection():
            return Selection.cursor(self._qt_cursor_location())
        doc = self.document()
        anchor_blk = doc.findBlock(cursor.anchor())
        pos_blk = doc.findBlock(cursor.position())
        return Selection(
            (anchor_blk.blockNumber(), cursor.anchor() - anchor_blk.position()),
            (pos_blk.blockNumber(), cursor.position() - pos_blk.position()),
        )

    @property
    def neovim_selection(self) -> Selection:
        return self._qt_selection()

    @property
    def neovim_cursor_location(self) -> Location:
        return self._cursor_location

    @property
    def neovim_indent_width(self) -> int:
        return 4

    @property
    def neovim_wrap_width(self) -> int:
        char_w = max(1, self.fontMetrics().averageCharWidth())
        return max(1, self.viewport().width() // char_w)

    @property
    def neovim_content_height(self) -> int:
        return self.visual_line_count()

    @property
    def neovim_attached(self) -> bool:
        return shiboken6.isValid(self)

    def neovim_bindings(self, profile):
        return [
            (binding.key, binding)
            for action_cls in PromptAction.members_with(PromptAction)
            for binding in DeclaredWidgetActions.key_bindings(action_cls)
            if issubclass(profile, binding.mode)
        ]

    def neovim_clear_history(self) -> None:
        self.document().clearUndoRedoStacks()

    def neovim_schedule_paint(self, owner: NeovimEditing) -> bool:
        if not shiboken6.isValid(self):
            return False
        self._pending_paint_owner = owner
        if not self._neovim_paint_timer.isActive():
            self._neovim_paint_timer.start()
        return True

    def _run_neovim_paint(self) -> None:
        owner = self._pending_paint_owner
        self._pending_paint_owner = None
        if owner is not None and shiboken6.isValid(self):
            owner.paint(self)

    def neovim_call_later(self, callback: Callable[[], object]) -> bool:
        if not shiboken6.isValid(self):
            return False
        QTimer.singleShot(0, callback)
        return True

    def _move_qt_cursor(self, location: Location) -> None:
        row, col = location
        doc = self.document()
        block = doc.findBlockByNumber(min(max(0, row), max(0, doc.blockCount() - 1)))
        pos = block.position() + min(max(0, col), len(block.text()))
        cursor = self.textCursor()
        if cursor.position() != pos or cursor.hasSelection():
            cursor.setPosition(pos)
            self.setTextCursor(cursor)

    def neovim_paint_selection(self, selection: Selection) -> None:
        self._cursor_location = selection.end
        if not self._syncing_from_engine:
            self._move_qt_cursor(selection.end)

    def neovim_finish_changes(self) -> None:
        text = self._engine_document.text
        self._syncing_from_engine = True
        try:
            if self.toPlainText() != text:
                super().setPlainText(text)
            self._move_qt_cursor(self._cursor_location)
        finally:
            self._syncing_from_engine = False
        self._paint_engine_regions()

    def neovim_invalidate_regions(self, regions: tuple[Selection, ...]) -> None:
        self._engine_regions = self._editing_mode.engine_regions()
        self._paint_engine_regions()

    def _paint_engine_regions(self) -> None:
        if not self._engine_regions:
            if self.extraSelections():
                self.setExtraSelections([])
            return
        scheme = self.composer.app.theme.color_scheme
        fmt = QTextCharFormat()
        fmt.setBackground(scheme.to_qcolor(scheme.selection_bg))
        fmt.setForeground(scheme.to_qcolor(scheme.selection_text))
        doc = self.document()
        max_block = max(0, doc.blockCount() - 1)
        extras: list[QTextEdit.ExtraSelection] = []
        for region in self._engine_regions:
            start_row, start_col = region.start
            end_row, end_col = region.end
            b0 = doc.findBlockByNumber(min(max(0, start_row), max_block))
            b1 = doc.findBlockByNumber(min(max(0, end_row), max_block))
            p0 = b0.position() + min(max(0, start_col), len(b0.text()))
            p1 = b1.position() + min(max(0, end_col), len(b1.text()))
            if p0 == p1:
                continue
            sel = QTextEdit.ExtraSelection()
            cursor = QTextCursor(doc)
            cursor.setPosition(min(p0, p1))
            cursor.setPosition(max(p0, p1), QTextCursor.MoveMode.KeepAnchor)
            sel.cursor = cursor
            sel.format = fmt
            extras.append(sel)
        self.setExtraSelections(extras)

    def neovim_show_mode(self, mode: NeovimEditing) -> None:
        self.sync_cursor_shape()
        self.composer.refresh_editing_mode()

    def neovim_refresh_bindings(self) -> None:
        self.composer.refresh_editing_mode()

    def neovim_notify(self, message: str, *, title: str, severity: Severity, timeout: float | None = None) -> None:
        self.composer.app.notify(message, title=title, severity=severity)

    def leave_modal_editor(self) -> None:
        """Move focus out of the composer, keeping the draft."""
        self.composer.offers.show_offers("", ())
        self.composer.host.leave_composer()

    # ---- Native `Standard` text-mutation hooks called polymorphically by `KeyMode` ----

    def set_native_text(self, text: str) -> None:
        super().setPlainText(text)

    def insert_native_text(self, text: str) -> None:
        super().insertPlainText(text)

    def clear_native_text(self) -> None:
        super().clear()

    def move_cursor(self, location: Location) -> None:
        self._move_qt_cursor(location)

    def move_native_cursor_to_end(self) -> None:
        self.moveCursor(QTextCursor.MoveOperation.End)

    def replace_native_span(self, row: int, start: int, end: int, text: str) -> None:
        block = self.document().findBlockByNumber(row)
        cursor = QTextCursor(block)
        cursor.setPosition(block.position() + start)
        cursor.setPosition(block.position() + end, QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(text)
        self.setTextCursor(cursor)

    def setPlainText(self, text: str) -> None:  # type: ignore[override]
        if self._syncing_from_engine:
            super().setPlainText(text)
            return
        self._engine_document = Document(text)
        self._editing_mode.set_text(self, text)

    def clear(self) -> None:  # type: ignore[override]
        if self._syncing_from_engine:
            super().clear()
            return
        self._engine_document = Document("")
        self._editing_mode.clear_text(self)

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        if self.composer.app._focused_editor is self:
            self.composer.app._focused_editor = None
        self.composer.focus_changed(False)

    def tell_place(self) -> None:
        """The input method's idea of where this editor is, which places Android's cursor
        handle and Paste menu. Qt refreshes it only when the editor itself moves in its parent,
        so a keyboard that moved the composer left both over the old place (2026-11-30)."""
        if self.hasFocus():
            place = self.mapTo(self.window(), QPoint(0, 0))
            input_method = QGuiApplication.inputMethod()
            input_method.setInputItemTransform(QTransform.fromTranslate(place.x(), place.y()))
            input_method.setInputItemRectangle(QRectF(self.rect()))

    @staticmethod
    def _show_ime_if_hidden() -> None:
        ime = QGuiApplication.inputMethod()
        if not ime.isVisible():
            ime.show()

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        if self._attached_mode is self._editing_mode:
            self._editing_mode.request_selection(self, self._qt_selection())
        # Defer the IME show() to the next event-loop tick. Firing inline inside
        # mousePressEvent reaches into Android's native IME path which recurses
        # into QAndroidPlatformOpenGLWindow::eglSurface() while the Qt event
        # dispatch still owns the surface — the platform plugin's deadlock
        # protector then SIGABRTs the app. Same class as #1885, #1901, #1911,
        # #1939 EGL fixes. Skip calling show() when the IME is already visible so
        # tapping inside an already-focused composer does not re-trigger Qt's
        # Android m_editText layout cycle.
        QTimer.singleShot(0, self._show_ime_if_hidden)

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.composer.app._focused_editor = self
        self._ensure_mode_attached()
        self.composer.focus_changed(True)
        # Only raise Android's soft keyboard on an explicit tap/click (MouseFocusReason),
        # never on implicit focus transfers when switching tabs or reactivating the window.
        if event.reason() == Qt.FocusReason.MouseFocusReason:
            QTimer.singleShot(0, self._show_ime_if_hidden)

    def event(self, event) -> bool:
        """A key a priority action answers is the action's, not the text control's: Enter
        sends and Shift+Enter starts a line through their declared actions, as Textual's
        prompt bindings beat its text area. Declining the shortcut override lets the
        shortcut fire."""
        if event.type() == QEvent.Type.ShortcutOverride and self.composer.app.action_keys.claims(
                event, workspace_keys=self.allows_application_commands):
            event.ignore()
            return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        offers = self.composer.offers
        key = event.key()
        # Offer navigation stays local — it's widget-scoped, not a declared action family.
        if offers.isVisible() and key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            offers.step(-1 if key == Qt.Key.Key_Up else 1)
            return
        if offers.isVisible() and key == Qt.Key.Key_Tab:
            offers.accept_current()
            return
        self._ensure_mode_attached()
        if (input_key := _qt_key_to_input(event)) is not None and self._editing_mode.send_key(self, *input_key):
            return
        super().keyPressEvent(event)

    def insertFromMimeData(self, source: QMimeData) -> None:  # type: ignore[override]
        """Route clipboard/dragged images through the composer's attachment path."""
        if not self.composer.paste_mime_data(source):
            super().insertFromMimeData(source)


class DraftComposer(InputBox, MentionEditor, DismissibleContract, QWidget, metaclass=PyQtWidgetMeta):
    """Mention-enabled editing without a conversation or delivery authority, Textual's
    `DraftPrompt` drawn natively: the offer list over the framed editor, the keys that move
    through and take an offer, and under it why a paste did not go. Enter hands what is typed
    to the host (`take_input`), which decides what becomes of it; the draft stays as typed.
    Every conversation composer is one of these with delivery added (`Composer`)."""

    # The declared TextEntryMode key spellings each prompt action exposes drive the Qt
    # composer's QShortcuts. Keeping the composer method as the callback (not the action's
    # own .apply, which expects a Textual `PromptTextArea`) lets both backends consume the
    # same key declarations without Qt dragging Textual's PromptSubmission chassis. A kind
    # of composer adds the actions only it answers.
    action_methods: ClassVar[tuple[tuple[type[PromptAction | MessageAction], Callable[..., None]], ...]]

    def __init__(self, host: DraftComposerHost, renderer: QtLineRenderer, placeholder: str) -> None:
        self._frame_ready = False
        super().__init__()
        self.host, self.renderer = host, renderer
        # The composer's area is its own surface (`area_tone`), as Textual's prompt area is.
        self.setObjectName("composer")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.given_placeholder = placeholder
        self.mention_candidates: tuple[MentionCandidate, ...] = ()
        self.dismissed_text = ""
        self._last_glyph: str | None = None
        self._last_fit_state: tuple[int, bool, int, int] | None = None
        self._last_offer_state: tuple | None = None
        self.offers = OfferList(self)
        self.editor = ComposerEditor(self)
        self.editor.setPlaceholderText(self.input_placeholder())
        self.editor.textChanged.connect(self.refresh_offers)
        self.editor.cursorPositionChanged.connect(self.refresh_offers)
        self.editor.textChanged.connect(self.fit_height)
        self.editor.document().documentLayout().documentSizeChanged.connect(
            lambda _size: self._schedule_fit_height()
        )
        self.editor.textChanged.connect(self.refresh_glyph)
        self.editor.setFrameShape(QFrame.Shape.NoFrame)
        self.editor.setStyleSheet("QPlainTextEdit { background: transparent; border: none }")
        self.glyph = QLabel()
        self.frame = QFrame()
        self.frame.setObjectName("prompt-frame")
        self.frame_layout = frame_layout = QVBoxLayout(self.frame)
        frame_layout.setSpacing(UiGap.tight)
        self.editor_row = editor_row = QHBoxLayout()
        editor_row.setContentsMargins(0, 0, 0, 0)
        editor_row.setSpacing(UiGap.tight)
        editor_row.addWidget(self.glyph, 0, Qt.AlignmentFlag.AlignTop)
        editor_row.addWidget(self.editor, 1)
        self.button_box = QWidget(self.frame)
        self.button_row = QHBoxLayout(self.button_box)
        self.button_row.setContentsMargins(0, 0, 0, 0)
        self.button_row.setSpacing(UiGap.tight)
        self.mode_badge = QtEditingModeBadge(renderer, self.button_box)
        self.button_row.addWidget(self.mode_badge)
        frame_layout.addLayout(editor_row)
        self.failure = self.line(FailureRole)
        # Reusable single-shot timers avoid per-call PySide QMetaObject::normalizedSignature
        # allocations from QTimer.singleShot(0, self, slot).
        self._fit_height_timer = single_shot_timer(self._run_scheduled_fit_height, parent=self)
        # The top-level window is the shared layout viewport. Android can keep that native
        # window at the physical screen size while occluding its bottom with the IME, even
        # under ADJUST_RESIZE, so the input method's own rectangle is the authority for the
        # visible part. Follow both facts: desktop resize (via the app's resizeEvent /
        # fit_safe_area -> viewport_geometry_changed) and Android keyboard geometry.
        self._viewport_window = host.app
        self._last_frame_width: int = 0
        self._input_method = QGuiApplication.inputMethod()
        self._input_method.keyboardRectangleChanged.connect(
            self._schedule_fit_height, Qt.ConnectionType.QueuedConnection
        )
        self._input_method.visibleChanged.connect(
            self._schedule_fit_height, Qt.ConnectionType.QueuedConnection
        )
        # Compact symbol buttons dock bottom-right beside `self.editor` in `editor_row`,
        # so the editor grows strictly by wrapped line count with zero blank line and zero
        # expand/collapse bounce when adding or removing characters.
        self.frame_row = frame_row = QHBoxLayout()
        frame_row.setSpacing(0)
        frame_row.addWidget(self.frame, 1)
        layout = vbox(self)
        # Textual's compose order: completions, the prompt container, then (a conversation
        # composer's) info bar (`widgets/prompt.py` `Prompt.compose`).
        layout.addWidget(self.offers)
        layout.addLayout(frame_row)
        layout.addWidget(self.failure)
        self.compose_delivery(layout)
        renderer.themed(self, self.paint_colours)
        # The declared prompt-action keys as QShortcuts: Enter, Shift+Enter, Escape, Ctrl+V.
        self._shortcuts = _bind_composer_shortcuts(self)
        self.place_input_box()
        self._frame_ready = True
        self.refresh_glyph()
        self.fit_height()

    def compose_delivery(self, layout: QVBoxLayout) -> None:
        """A draft delivers nothing: it has no queue rows, delivery controls, info bar or Send."""

    @property
    def app(self) -> ClientApplication:
        return self.host.app

    @property
    def settings(self):
        """The settings of the place this composer sits in: a view's override, else the app's."""
        return self.host.read_configuration_state.fields

    def place_input_box(self) -> None:
        """The input box setting's room, in cells, as Textual's `PromptContainer` and
        `PromptLabel` read it: the frame's margin and padding, the label's padding, and a
        border only where the box draws one."""
        box = self.settings.ui.input.box
        metrics = self.fontMetrics()
        cell, line = metrics.averageCharWidth(), metrics.lineSpacing()

        def cells(spacing):
            return spacing.left * cell, spacing.top * line, spacing.right * cell, spacing.bottom * line

        self.frame_row.setContentsMargins(*cells(box.frame_margin))
        # The editor spans the full frame width above a compact bottom-right action strip
        # (`button_box`), so wrapped lines have zero dead space above `+`/`➤` and adding or
        # removing characters never bounces composer height.
        left, top, right, bottom = cells(box.frame_padding)
        room = max(4, round(line * 0.45))
        self.frame.layout().setContentsMargins(left, top + room, right, bottom + max(2, room // 2))
        left, top, right, bottom = cells(box.label_padding)
        # The glyph's text sits on the editor's first line, below the document's own margin.
        self.glyph.setContentsMargins(left, top + self.editor.document_margin(), right, bottom)
        self.offers.rows = self.settings.ui.input.completion_rows
        self.offers.fit_offer_height()
        self.focus_changed(self.editor.hasFocus())
        self.fit_buttons()
        self.fit_height()

    def add_box_button(self, button: QPushButton) -> None:
        """Dock a compact symbol button in the trailing group beside the final text row (Send
        last, Attach before it)."""
        button.setParent(self.button_box)
        # Send is added first and stays last; every later button goes before it.
        if self.box_buttons:
            self.box_buttons = (*self.box_buttons[:-1], button, *self.box_buttons[-1:])
            self.button_row.insertWidget(self.button_row.count() - 1, button, 0, Qt.AlignmentFlag.AlignBottom)
        else:
            self.box_buttons = (button,)
            self.button_row.addWidget(button, 0, Qt.AlignmentFlag.AlignBottom)
        self.fit_buttons()
        self.fit_height()

    box_buttons: tuple[QPushButton, ...] = ()
    _button_metrics: tuple[int, int] = (4, 4)

    def fit_buttons(self) -> None:
        """Compact square symbol buttons matching one line of the editor."""
        line = self.fontMetrics().lineSpacing()
        height = max(18, line + max(4, round(line * 0.3)))
        width = height + max(2, round(line * 0.2))
        radius = max(3, round(height * 0.2))
        pad_x = max(2, round(line * 0.2))
        self._button_metrics = (pad_x, radius)
        for button in self.box_buttons:
            font = QFont(self.font())
            font.setPointSizeF(font.pointSizeF() * 1.15 if font.pointSizeF() > 0 else 13.0)
            button.setFont(font)
            button.setStyleSheet(f"QPushButton {{ padding: 0px {pad_x}px; border-radius: {radius}px; }}")
            button.setFixedSize(width, height)

    def update_prompt(self) -> None:
        """A leading symbol or the placeholder setting changed: draw both again."""
        self.refresh_glyph()
        self.editor.setPlaceholderText(self.input_placeholder())

    def input_placeholder(self) -> str:
        """What the empty editor shows: the placeholder this composer's kind gave it."""
        return self.given_placeholder

    def area_sheet(self) -> str:
        """The area's tone: the composer's own surface (Textual paints it through TonePaint)."""
        return f"#composer {{ background: {self.renderer.theme(self.area_tone)} }}"

    def paint_colours(self) -> None:
        """The area's tone, inherited text/placeholder ink, the offer list, the glyph and
        the frame's border, under the renderer's current scheme."""
        self.renderer.apply_sheet(self, self.area_sheet())
        fg = self.renderer.theme(self.text_colour)
        placeholder = self.renderer.theme(self.placeholder_colour)
        # Qt's QStyleSheetStyle ignores QPalette.PlaceholderText once a stylesheet is set on
        # QPlainTextEdit, falling back to black; declare placeholder-text-color in QSS too.
        self.renderer.apply_sheet(
            self.editor,
            f"QPlainTextEdit {{ background: transparent; border: none;"
            f" color: {fg}; placeholder-text-color: {placeholder}; }}",
        )
        self.renderer.apply_palette(
            self.editor,
            {QPalette.ColorRole.Text: fg, QPalette.ColorRole.PlaceholderText: placeholder},
        )
        self.renderer.apply_sheet(
            self.offers,
            self.renderer.item_list_sheet("QListWidget"),
        )
        self.renderer.apply_sheet(self.glyph, self.renderer.colour_style(SecondaryColour))
        self.offers.rows = self.settings.ui.input.completion_rows
        self.offers.fit_offer_height()
        self.focus_changed(self.editor.hasFocus())

    def focus_changed(self, focused: bool) -> None:
        """The frame's border follows focus (Textual's `PromptContainer.border`), and the
        cursor shape follows the active editing mode."""
        colour = self.renderer.theme(PrimaryColour if focused else MutedColour)
        field = self.renderer.theme(self.input_tone)
        self.renderer.apply_sheet(self.frame, self.settings.ui.input.box.qt_frame_sheet(field, colour))
        self.editor.sync_cursor_shape()
        self.mode_badge.present_editing_mode(self.editor.editing_mode, focused)
        self._schedule_fit_height()

    def refresh_editing_mode(self) -> None:
        self.editor.sync_cursor_shape()
        self.mode_badge.present_editing_mode(self.editor.editing_mode, self.editor.hasFocus())
        self._schedule_fit_height()

    def refresh_glyph(self) -> None:
        symbol = self.prompt_symbol(self.text, False)
        if symbol != self._last_glyph:
            self._last_glyph = symbol
            self.glyph.setText(symbol)

    def line(self, role: type[LineRole]) -> WrappedText:
        label = WrappedText()
        self.renderer.bind_role_color(label, role)
        label.setContentsMargins(UiGap.frame, 0, UiGap.frame, 0)
        label.hide()
        return label

    def _non_editor_height(self, footer_room: int) -> int:
        """Vertical pixels inside this composer outside `self.editor` itself."""
        frame_row_m = self.frame_row.contentsMargins()
        frame_m = self.frame_layout.contentsMargins()
        overhead = (
            frame_row_m.top() + frame_row_m.bottom()
            + frame_m.top() + frame_m.bottom()
            + self.settings.ui.input.box.qt_border_pixels
            + footer_room
        )
        layout = self.layout()
        if layout is not None:
            layout_m = layout.contentsMargins()
            overhead += layout_m.top() + layout_m.bottom()
            overhead += sum(widget.sizeHint().height() for widget in visible_layout_widgets(layout))
        spacing = self.frame_layout.spacing()
        overhead += sum(widget.sizeHint().height() + spacing for widget in visible_layout_widgets(self.frame_layout))
        return overhead

    def fit_height(self) -> None:
        """Fit full-width text and apply the shared trailing-group placement."""
        typed = self.editor.visual_line_count()
        line_spacing = self.editor.line_height()
        doc_margin = self.editor.document_margin()
        frame_width = self.editor.frameWidth()
        window_h = self.visible_viewport_height()
        view_h = self.host.composer_viewport_height(window_h)
        lines = self.visible_editor_lines(typed, view_h, line_spacing, 2 * doc_margin)
        controls = self.button_row.sizeHint()
        reserved_footer = UiGap.tight + controls.height()
        max_editor_h = self.host.composer_max_height(window_h) - self._non_editor_height(reserved_footer)
        editor_overhead = 2 * (doc_margin + frame_width) + 1
        max_fitting_lines = max(1, (max_editor_h - editor_overhead) // max(1, line_spacing))
        lines = min(lines, max_fitting_lines)
        scrollable = typed > lines
        available = max(0, self.editor.width() - 2 * (doc_margin + frame_width))
        tail = self.trailing_controls(
            available, controls.width(), self.editor.last_line_width, typed, lines, UiGap.tight
        )
        text_height = self.editor.height_for(lines)
        below_text = scrollable or tail.row >= lines
        if below_text:
            footer_room = reserved_footer
            editor_h = text_height
        else:
            footer_room = 0
            row_top = self.editor.height_for(tail.row) - doc_margin - frame_width - 1
            editor_h = max(text_height, row_top + controls.height() + doc_margin + frame_width + 1)
        state = (lines, scrollable, editor_h, footer_room)
        changed = state != self._last_fit_state
        if changed:
            self._last_fit_state = state
            self.editor.setVerticalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAsNeeded if scrollable else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )
            self.editor.setViewportMargins(0, 0, 0, 0)
            self.editor_row.setContentsMargins(0, 0, 0, footer_room)
            self.editor.setFixedHeight(editor_h)
        self.frame_layout.activate()
        if changed:
            self.frame.updateGeometry()
            self.updateGeometry()
        button_y = (
            self.editor.y() + text_height + UiGap.tight
            if below_text
            else self.editor.y() + self.editor.height_for(tail.row) - doc_margin - frame_width - 1
        )
        self.button_box.setGeometry(
            self.editor.x() + doc_margin + frame_width + tail.left,
            button_y,
            controls.width(),
            controls.height(),
        )
        self.button_box.raise_()
        if scrollable:
            self.editor.ensureCursorVisible()
        else:
            bar = self.editor.verticalScrollBar()
            if bar.value() != 0:
                bar.setValue(0)

    def visible_viewport_height(self) -> int:
        """The window height not hidden by safe-area margins or the platform input method.

        On Android 15, ``ToadActivity`` folds ``WindowInsets.Type.ime()`` into
        ``safeAreaMarginsChanged`` (applied as ``contentsMargins`` on the top-level window),
        so ``contentsRect().height()`` already excludes the keyboard and status bar without
        resizing the EGL surface. Taking the smaller of ``contentsRect().height()`` and
        ``rect().height() - keyboardRectangle`` avoids double-subtracting while still
        respecting ``QInputMethod.keyboardRectangle()`` on older Android and tests.
        """
        viewport = self._viewport_window.rect()
        covered = (
            viewport.intersected(self._input_method.keyboardRectangle().toRect()).height()
            if self._input_method.isVisible()
            else 0
        )
        return max(1, min(self._viewport_window.contentsRect().height(), viewport.height() - covered))

    @Slot()
    def _schedule_fit_height(self) -> None:
        """Defer editor resize off QAndroidInputContext::runOnQtThread() and top-level resize.

        On Qt-for-Android, QInputMethod emits keyboardRectangleChanged and visibleChanged
        synchronously while QAndroidInputContext::runOnQtThread() holds the platform deadlock
        protector; resizing the editor inline flushes the backing store into
        QAndroidPlatformOpenGLWindow::eglSurface() and SIGABRTs. Queued delivery plus a
        coalesced zero-delay tick on `self` lets the IME hook unwind first and skips
        destroyed composers.
        """
        if not self._fit_height_timer.isActive():
            self._fit_height_timer.start()

    def _run_scheduled_fit_height(self) -> None:
        # A parked editor can outlive its last tab. Never measure that old host.
        if self.isVisible():
            self.fit_height()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._schedule_fit_height()

    def moveEvent(self, event) -> None:  # type: ignore[override]
        super().moveEvent(event)
        self.editor.tell_place()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        # The frame's rows are laid out by now, so a strip shown above the editor is counted.
        self.editor.tell_place()
        width = self.frame.width()
        if width != self._last_frame_width:
            self._last_frame_width = width
            self._schedule_fit_height()


    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        """Refit box margins, floating buttons and height when the app text scale changes."""
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange and self._frame_ready:
            self.place_input_box()

    @property
    def text(self) -> str:
        return self.editor.toPlainText()

    # Offers

    def mention_candidates_changed(self) -> None:
        self.refresh_offers()

    def refresh_offers(self) -> None:
        cursor = self.editor.textCursor()
        has_sel = cursor.hasSelection()
        block = cursor.block()
        block_text = block.text()
        state = (block.blockNumber(), cursor.positionInBlock(), block_text, has_sel,
                 self.mention_candidates, self.dismissed_text)
        if state == self._last_offer_state:
            return
        self._last_offer_state = state
        if has_sel or (self.dismissed_text and self.text == self.dismissed_text):
            self.offers.show_offers("", ())
        else:
            self.offer_at(cursor)

    def offer_at(self, cursor: QTextCursor) -> None:
        """What the cursor is typing offers: the threads an @ there names."""
        block = cursor.block()
        mention = MentionCompletion.at_cursor(block.text(), block.blockNumber(), cursor.positionInBlock())
        self.offers.show_offers(MentionCompletion.title, tuple(
            MentionOffer(mention, candidate) for candidate in mention.options(self.mention_candidates)))

    def dismiss(self) -> None:
        self.dismissed_text = self.text
        self.offers.show_offers("", ())

    def replace_span(self, row: int, start: int, end: int, text: str) -> None:
        self.editor.editing_mode.replace_span(self.editor, row, start, end, text)

    # Handing the text over

    def submit(self) -> None:
        """What `SubmitAction` (Enter) calls: the host takes what is typed, and the draft stays."""
        self.host.take_input(SubmitAction().submission_event(self.text, False, ()))

    def _insert_newline(self) -> None:
        """What `NewlineAction` (Shift+Enter, Ctrl+J) calls — a real `\\n`, not a submit."""
        self.editor.editing_mode.insert_text(self.editor, "\n")

    def paste_clipboard(self) -> None:
        """What `PasteClipboardAction` (Ctrl+V) calls in Standard, Vim Insert, and Vim Normal:
        attaches a clipboard image as PNG or inserts clipboard text at the cursor."""
        if self.editor.isReadOnly():
            return
        clipboard = QApplication.clipboard()
        mime = clipboard.mimeData()
        if mime is None or not self.paste_mime_data(mime):
            image = clipboard.image()
            if not image.isNull():
                self._paste_qimage(image)
                return
            text = clipboard.text()
            if text:
                self.editor.editing_mode.insert_text(self.editor, text)

    def paste_mime_data(self, mime: QMimeData) -> bool:
        """Handle image or text MIME data; return True when handled."""
        if self.editor.isReadOnly():
            return False
        if mime.hasImage():
            data = mime.imageData()
            image = as_qimage(data) or QImage(data)
            if not image.isNull():
                self._paste_qimage(image)
                return True
        if mime.hasText():
            text = mime.text()
            if text:
                self.editor.editing_mode.insert_text(self.editor, text)
                return True
        return False

    def _paste_qimage(self, image: QImage) -> None:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not image.save(buffer, "PNG"):
            self.show_failure("Could not encode clipboard image as PNG.")
            return
        png_bytes = bytes(buffer.data())
        if png_bytes:
            self.attach_pasted_png(png_bytes)

    def attach_pasted_png(self, data: bytes) -> None:
        """What a pasted PNG does on a non-file composer: save locally and insert `@path`,
        matching Textual's `Prompt.png_pasted`."""
        try:
            path = save_clipboard_png(data)
        except (OSError, ValueError) as error:
            self.show_failure(f"Paste failed: {error}")
            return
        reference = f'@"{path}"' if any(char.isspace() for char in str(path)) else f"@{path}"
        self.editor.editing_mode.insert_text(self.editor, f" {reference} ")

    def dismiss_control(self) -> None:
        """What `DismissAction` calls — hide completion offers, or hand Escape to the active
        `KeyMode` (`Standard` leaves the composer; `NeovimEditing` sends `<Esc>` to Neovim so
        Insert/Visual returns to Normal and idle Normal triggers `StandardEditingAction`)."""
        if self.offers.isVisible():
            self.dismiss()
            return
        self.editor.editing_mode.dismiss_input(self.editor)

    def append_to_draft(self, suffix: str) -> None:
        self.editor.editing_mode.move_to_end(self.editor)
        self.editor.editing_mode.insert_text(self.editor, suffix)

    def show_failure(self, text: str) -> None:
        self.failure.setText(text)
        self.failure.show()

    action_methods = (
        (SubmitAction, submit),
        (DismissAction, dismiss_control),
        (NewlineAction, _insert_newline),
        (PasteClipboardAction, paste_clipboard),
    )
