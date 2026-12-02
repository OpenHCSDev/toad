"""Real widget tests for composer editing modes, Neovim, vimium hints."""

from __future__ import annotations
import asyncio
import os
from types import SimpleNamespace
import pytest
import shiboken6
from PySide6.QtCore import QEvent, QMimeData, QRect, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QImage, QKeyEvent, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QStyleOptionViewItem, QTreeWidget, QTreeWidgetItem, QWidget
from pyqt_reactive.widgets.shared.list_item_delegate import LAYOUT_ROLE
from pyqt_reactive.widgets.shared.styled_text_layout import Segment, StyledTextLayout
from toad.client.input_modality import KeyboardInput, TouchInput
from toad.client.message_files import MessagePromptComposer
from toad.client.prompt_composer import PromptComposer
from toad.client.sidebar_filter import SidebarFilter, SidebarSearchField
from toad.client.theme_tones import InputPlaceholderToneColour, ScrollbarTones, SidebarToggleToneColour
from toad.key_modes import Standard, VimInsert, VimNormal
from toad.markdown_links import LinkContext
from toad.message_rows import IrcMessageStyle, MarkdownMessageStyle
from toad.neovim_editing import HostsNeovim
from toad.patch import DiffSettings
from toad.prompt_actions import PasteClipboardAction
from toad.qt.action_shortcuts import _qt_sequences
from toad.qt.composer import Composer, ComposerEditor, HeldPasteMimePayload, QtMessageComposer, _qt_key_to_input
from toad.qt.history import HistoryRowDelegate
from toad.qt.lines import QtLineRenderer
from toad.qt.name_wave import PaintedRowTone, QtNameWaveDelegate, QtSessionTabBar
from toad.qt.prompt_stack import QtEditingModeBadge
from toad.qt.side_bar import QtSideBar, QtSideBarToggle
from toad.qt.sidebar_panel import QtSidebarSearch
from toad.qt.sidebar_tree import _scrollbar_qss
from toad.sidebar_layout import SidebarLayout, SidebarSurface, SidebarToggleFace
from toad.sidebar_placement import ChannelsSidebarPlacement
from toad.terminal_origin import TerminalOrigin
from toad.widgets.side_bar import SideBar, SideBarToggle, SidebarSearch
from ui_theme.catalog import SCHEMES
from ui_theme.scheme import BlockCursorBackgroundColour, BlockCursorForegroundColour, PrimaryColour


def test_qt_composer_dismiss_control_dispatches_to_editing_mode() -> None:
    dismissed: list[object] = []
    hidden_offers: list[tuple] = []

    composer = Composer.__new__(Composer)
    composer.offers = SimpleNamespace(
        isVisible=lambda: False,
        show_offers=lambda title, offers: hidden_offers.append((title, offers)),
    )
    editor = SimpleNamespace(
        editing_mode=SimpleNamespace(dismiss_input=lambda ed: dismissed.append(ed)),
        toPlainText=lambda: "draft",
    )
    composer.editor = editor

    # With offers hidden, Escape dispatches polymorphically to `editing_mode.dismiss_input(editor)`
    # (in real Neovim that queues `<Esc>`, exiting Insert/Visual -> Normal and idle Normal -> history).
    composer.dismiss_control()
    assert dismissed == [editor]
    assert hidden_offers == []

    # With offers visible, Escape hides offers without touching the editing engine.
    composer.offers = SimpleNamespace(
        isVisible=lambda: True,
        show_offers=lambda title, offers: hidden_offers.append((title, offers)),
    )
    composer.dismiss_control()
    assert dismissed == [editor]
    assert hidden_offers == [("", ())]


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_qt_vim_ctrl_v_pastes_clipboard_image_in_normal_and_insert_modes() -> None:
    _app()
    assert any(action is PasteClipboardAction for action, _method in Composer.action_methods)

    pasted_pngs: list[bytes] = []
    composer = QtMessageComposer.__new__(QtMessageComposer)
    composer.editor = SimpleNamespace(isReadOnly=lambda: False, insertPlainText=lambda _t: None)
    composer.show_failure = lambda msg: (_ for _ in ()).throw(AssertionError(msg))
    composer.file_picked = lambda name, data, mime: pasted_pngs.append(data)

    img = QImage(4, 4, QImage.Format.Format_ARGB32)
    img.fill(QColor("#90a827"))
    mime = QMimeData()
    mime.setImageData(img)
    assert composer.paste_mime_data(HeldPasteMimePayload(mime)) is True
    assert len(pasted_pngs) == 1
    assert pasted_pngs[0].startswith(b"\x89PNG\r\n\x1a\n")

    # Clipboard text fallback dispatches through `editing_mode.insert_text`.
    inserted: list[str] = []
    composer.editor = SimpleNamespace(
        isReadOnly=lambda: False,
        editing_mode=SimpleNamespace(insert_text=lambda _ed, text: inserted.append(text)),
    )
    text_mime = QMimeData()
    text_mime.setText("pasted text")
    assert composer.paste_mime_data(HeldPasteMimePayload(text_mime)) is True
    assert inserted == ["pasted text"]


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_qt_composer_embeds_real_neovim_normal_insert_visual_command_and_escape_boundary() -> None:
    """Real embedded Neovim (`nvim`) drives Qt `ComposerEditor`: text objects (`diw`),
    Visual selection highlights (`vbb`), Command mode (`:`), block/beam cursor, and
    `<Esc>` engine boundary leaving idle Normal to focus conversation history."""
    from pyqt_reactive.theming import ColorScheme
    from qasync import QEventLoop

    app = _app()

    class _NeovimHost(HostsNeovim):
        def __init__(self) -> None:
            self.theme = SimpleNamespace(color_scheme=ColorScheme())
            self.notices: list[tuple[str, str, str]] = []

        def start_neovim_task(self, coro):
            return asyncio.get_running_loop().create_task(coro)

        def notify(self, message: str, *, title: str = "", severity: str = "information") -> None:
            self.notices.append((title, severity, message))

    loop = QEventLoop(app)
    asyncio.set_event_loop(loop)

    async def _exercise() -> None:
        nv_host = _NeovimHost()
        focused_messages: list[bool] = []
        refreshed_labels: list[str] = []
        fake_composer = SimpleNamespace(
            settings=SimpleNamespace(ui=SimpleNamespace(key_mode=VimNormal)),
            offers=SimpleNamespace(isVisible=lambda: False, show_offers=lambda _t, _o: None),
            app=nv_host,
            host=SimpleNamespace(leave_composer=lambda: focused_messages.append(True)),
            refresh_editing_mode=lambda: refreshed_labels.append(editor.editing_mode.label),
        )
        editor = ComposerEditor(fake_composer)
        try:
            async def _wait_for(predicate, *, timeout: float = 5.0) -> None:
                deadline = asyncio.get_running_loop().time() + timeout
                while not predicate():
                    if asyncio.get_running_loop().time() >= deadline:
                        raise AssertionError(
                            f"timed out waiting: text={editor.toPlainText()!r} "
                            f"label={editor.editing_mode.label!r} "
                            f"regions={len(editor.extraSelections())} "
                            f"focused_messages={focused_messages}"
                        )
                    await asyncio.sleep(0.02)

            def _press(key: Qt.Key, text: str = "", mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier) -> None:
                ev = QKeyEvent(QEvent.Type.KeyPress, key, mods, text)
                editor.keyPressEvent(ev)

            # Real Neovim starts in NORMAL with block cursor.
            await _wait_for(lambda: editor.editing_mode.label == "NORMAL" and editor.editing_mode.completed)
            assert editor.overwriteMode() is True

            # Enter INSERT, type "hello world", check beam cursor.
            _press(Qt.Key.Key_I, "i")
            for ch in "hello world":
                key = Qt.Key.Key_Space if ch == " " else getattr(Qt.Key, f"Key_{ch.upper()}")
                _press(key, ch)
            await _wait_for(lambda: editor.toPlainText() == "hello world" and editor.editing_mode.label == "INSERT")
            assert editor.overwriteMode() is False

            # Real Vim text object: <Esc> -> NORMAL, `b` -> "world", `diw` -> deletes "world"!
            _press(Qt.Key.Key_Escape)
            await _wait_for(lambda: editor.editing_mode.label == "NORMAL")
            assert editor.overwriteMode() is True
            for ch in "bdiw":
                _press(getattr(Qt.Key, f"Key_{ch.upper()}"), ch)
            await _wait_for(lambda: editor.toPlainText() == "hello ")

            # Real Visual selection: `vhhh` paints Qt ExtraSelections!
            for ch in "vhhh":
                _press(getattr(Qt.Key, f"Key_{ch.upper()}"), ch)
            await _wait_for(
                lambda: editor.editing_mode.label == "VISUAL" and len(editor.extraSelections()) > 0
            )

            # <Esc> exits Visual -> Normal and clears ExtraSelections.
            _press(Qt.Key.Key_Escape)
            await _wait_for(
                lambda: editor.editing_mode.label == "NORMAL" and len(editor.extraSelections()) == 0
            )

            # `:` enters real Neovim COMMAND mode (live command line shown in badge), `<Esc>` exits back to NORMAL.
            _press(Qt.Key.Key_Colon, ":")
            await _wait_for(lambda: editor.editing_mode.label == "COMMAND :")
            _press(Qt.Key.Key_Escape)
            await _wait_for(lambda: editor.editing_mode.label == "NORMAL")

            # `<Esc>` in idle NORMAL crosses `StandardEditingAction` engine boundary -> focuses messages, keeping draft!
            assert focused_messages == []
            _press(Qt.Key.Key_Escape)
            await _wait_for(lambda: focused_messages == [True])
            assert editor.toPlainText() == "hello "
            assert nv_host.notices == []
        finally:
            await editor.editing_mode.close()
            await nv_host.close_neovim()

    try:
        loop.run_until_complete(_exercise())
    finally:
        loop.close()
        asyncio.set_event_loop(None)


def _app() -> QApplication:
    return QApplication.instance() or QApplication([])


def test_qt_vimium_hints_polymorphic_dispatch_and_themed_keymap_screen() -> None:
    """Hoisted Vimium UI hints (`OpenHintsAction`/`OpenContextHintsAction`, `HintSessionState`,
    `QtHintTarget`, `QtHintOverlay`) dispatch primary/context hints polymorphically across Qt
    controls, and `QtKeymapScreen` receives real `ActionKeys.focused_invocations()` + theme QSS."""
    from PySide6.QtWidgets import QVBoxLayout
    from toad.client.application_actions import KeymapAction, SettingsAction
    from toad.client.hints import ContextHint, OpenContextHintsAction, OpenHintsAction, PrimaryHint
    from toad.hint_labels import FullKeyHintLabels, NextLetterHintLabels
    from toad.keymap import KeyInvocationId, Keymap
    from toad.client.theme_tones import FloatToneColour
    from toad.qt.action_shortcuts import ActionKeys
    from toad.qt.hints import QtHintOverlay
    from toad.qt.keymap_screen import QtKeymapScreen
    from toad.qt.tap_flash import QtPushButton
    from ui_theme.scheme import BackgroundColour

    app = _app()
    scheme = SCHEMES[0]
    renderer = QtLineRenderer(scheme, LinkContext(None, ()), DiffSettings())

    # 1. Shared declared hint actions carry the exact saved_key names across Textual & Qt.
    assert OpenHintsAction.saved_key_name() == "OpenHintsAction"
    assert OpenContextHintsAction.saved_key_name() == "OpenContextHintsAction"

    # 2. Polymorphic QtHintTarget collection + progressive narrowing + Backspace + match activation.
    host = QWidget()
    host.resize(320, 200)
    layout = QVBoxLayout(host)
    clicks: list[str] = []
    btn_a = QtPushButton("Alpha", host)
    btn_a.clicked.connect(lambda: clicks.append("alpha"))
    btn_b = QtPushButton("Beta", host)
    btn_b.clicked.connect(lambda: clicks.append("beta"))
    clock = SimpleNamespace(enabled=False, scrolling=False)
    tabs = QtSessionTabBar(clock, QColor("#90a827"), QColor("#c3c3c3"), QColor("#888888"))
    tabs.setParent(host)
    tabs.show_tabs([("#comms", "c1"), ("#nra", "c2")])
    tab_clicks: list[int] = []
    tab_menus: list[object] = []
    tabs.tabBarClicked.connect(tab_clicks.append)
    tabs.customContextMenuRequested.connect(tab_menus.append)
    layout.addWidget(btn_a)
    layout.addWidget(btn_b)
    layout.addWidget(tabs)
    host.show()
    app.processEvents()

    overlay = QtHintOverlay(host, renderer)
    assert overlay.open_for(PrimaryHint(), FullKeyHintLabels) is True
    # 2 buttons + 2 visible tabs (+ their close buttons) = >= 4 primary targets, sorted by (y, x).
    assert len(overlay.entries) >= 4
    first_key = overlay.entries[0].key
    # Paint path exercises FullKeyHintLabels + theme colours cleanly.
    img = QImage(320, 200, QImage.Format.Format_ARGB32_Premultiplied)
    overlay.render(img)
    # Pressing first key activates btn_a ("alpha") and hides overlay.
    for ch in first_key:
        ev = QKeyEvent(QEvent.Type.KeyPress, getattr(Qt.Key, f"Key_{ch.upper()}"), Qt.KeyboardModifier.NoModifier, ch)
        overlay.keyPressEvent(ev)
    assert clicks == ["alpha"]
    assert not overlay.isVisible()

    # Context hints collect ONLY ContextHint targets (the 2 tabs, NOT plain buttons!).
    assert overlay.open_for(ContextHint(), NextLetterHintLabels) is True
    assert len(overlay.entries) == 2
    ctx_key = overlay.entries[0].key
    ev = QKeyEvent(QEvent.Type.KeyPress, getattr(Qt.Key, f"Key_{ctx_key.upper()}"), Qt.KeyboardModifier.NoModifier, ctx_key)
    overlay.keyPressEvent(ev)
    assert len(tab_menus) == 1
    assert not overlay.isVisible()

    # 3. ActionKeys.focused_invocations() reports real bound actions, ctrl+comma maps to Ctrl+,,
    # and QtKeymapScreen themes cleanly across schemes including ansi-dark.
    settings = SimpleNamespace(ui=SimpleNamespace(key_mode=VimNormal, keymap=Keymap()))
    ak = ActionKeys(lambda: settings)
    ak.bind(host, KeymapAction(), lambda: None, Qt.ShortcutContext.ApplicationShortcut)
    settings_shortcut = ak.bind(host, SettingsAction(), lambda: None, Qt.ShortcutContext.ApplicationShortcut)
    assert [seq.toString() for seq in settings_shortcut.keys()] == ["Ctrl+,"]
    ak.bind(host, OpenHintsAction(), lambda: None, Qt.ShortcutContext.WindowShortcut)
    focused = ak.focused_invocations()
    assert KeyInvocationId(KeymapAction().key_identity()) in focused
    assert KeyInvocationId(SettingsAction().key_identity()) in focused

    host.renderer = renderer
    host.settings = settings
    host.run_operation = lambda _kind, fn: None
    dialog = QtKeymapScreen(host, focused)
    assert renderer.theme(BackgroundColour) in dialog.styleSheet()
    assert renderer.theme(FloatToneColour) in dialog.styleSheet()
    assert dialog.table.rowCount() >= 2
    dialog.close()

    from toad.qt.theme import offered_schemes
    for scheme_obj in offered_schemes(os.environ).values():
        scheme_renderer = QtLineRenderer(scheme_obj, LinkContext(None, ()), DiffSettings())
        host.renderer = scheme_renderer
        themed_dialog = QtKeymapScreen(host, focused)
        assert scheme_renderer.theme(FloatToneColour) in themed_dialog.styleSheet()
        themed_dialog.close()
    host.close()


def test_qt_standard_mode_moves_to_the_end_of_the_text() -> None:
    """Accepting a slash command and restoring a failed send's draft put the cursor at the end
    of the text through the key mode. Standard's move read a Textual document's end, and on Qt
    `document` is a method: it raised AttributeError instead."""
    QApplication.instance() or QApplication([])
    composer = SimpleNamespace(
        settings=SimpleNamespace(ui=SimpleNamespace(key_mode=Standard)),
        offers=SimpleNamespace(isVisible=lambda: False, show_offers=lambda _t, _o: None),
        host=SimpleNamespace(leave_composer=lambda: None),
        refresh_editing_mode=lambda: None,
    )
    editor = ComposerEditor(composer)
    try:
        assert isinstance(editor.editing_mode, Standard)
        editor.setPlainText("/model \nsecond line")
        cursor = editor.textCursor()
        cursor.setPosition(0)
        editor.setTextCursor(cursor)
        editor.editing_mode.move_to_end(editor)
        assert editor.textCursor().position() == len("/model \nsecond line")
    finally:
        shiboken6.delete(editor)
