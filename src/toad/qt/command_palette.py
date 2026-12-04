"""Qt fuzzy command palette dialog over the shared ``CommandPaletteView`` / ``CommandPaletteState``."""

from __future__ import annotations

import asyncio
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import (
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QVBoxLayout,
    QWidget,
)
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    FloatToneColour,
    ForegroundColour,
    MutedColour,
    RuleColour,
)

from toad.client.command_palette import (
    CommandPaletteView,
    PaletteItem,
    run_palette_item,
)
from toad.qt.metrics import UiGap
from toad.qt.presented_window import PresentedWindow


class QtCommandPaletteDialog(PresentedWindow, CommandPaletteView, QDialog):
    """Searchable fuzzy command palette (actions + quick thread/channel jumps) for Qt."""

    _ITEM_ROLE = Qt.ItemDataRole.UserRole

    def __init__(self, app, parent: QWidget | None = None) -> None:
        qt_parent = parent if parent is not None else (app if isinstance(app, QWidget) else None)
        super().__init__(qt_parent)
        self._app = app
        self._state = self.create_palette_state()
        self._all_items: tuple[PaletteItem, ...] = self._state.entries(app)
        self.setWindowTitle("Command palette")
        self.resize(560, 440)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.dialog, UiGap.dialog, UiGap.dialog, UiGap.dialog)
        layout.setSpacing(UiGap.tight)

        self.search_input = QLineEdit(self)
        self.search_input.setObjectName("toad-palette-search")
        self.search_input.setPlaceholderText("Type a command, @thread, or #channel…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(self._refilter)
        self.search_input.returnPressed.connect(self._activate_current)
        self.search_input.installEventFilter(self)
        layout.addWidget(self.search_input)

        self.results = QListWidget(self)
        self.results.setObjectName("toad-palette-list")
        self.results.itemActivated.connect(lambda _item: self._activate_current())
        layout.addWidget(self.results, 1)

        self.hint_label = QLabel("↑↓ navigate · Enter run · Esc close", self)
        self.hint_label.setObjectName("toad-palette-hint")
        layout.addWidget(self.hint_label)

        app.renderer.themed(self, self._paint_theme)
        self._refilter("")
        self.search_input.setFocus()

    def _paint_theme(self) -> None:
        r = self._app.renderer
        fg = r.theme(ForegroundColour)
        muted = r.theme(MutedColour)
        bg = r.theme(BackgroundColour)
        surface = r.theme(FloatToneColour)
        rule = r.theme(RuleColour)
        accent = r.theme(AccentColour)
        self.setStyleSheet(
            f"QDialog {{ background: {surface}; color: {fg}; }}"
            f"#toad-palette-search, #toad-palette-list {{ background: {bg}; color: {fg};"
            f" border: 1px solid {rule}; border-radius: 4px; padding: 4px; }}"
            f"#toad-palette-search:focus {{ border-color: {accent}; }}"
            f"#toad-palette-hint {{ color: {muted}; }}"
        )

    def _refilter(self, query: str) -> None:
        self.results.clear()
        matched = self._state.filter(query, self._all_items)
        for entry in matched:
            prefix = f"[{entry.category}] " if entry.category != "Action" else ""
            suffix = f"   ({entry.key_display})" if entry.key_display else ""
            row = QListWidgetItem(f"{prefix}{entry.label}{suffix}")
            row.setData(self._ITEM_ROLE, entry)
            if entry.description:
                row.setToolTip(entry.description)
            self.results.addItem(row)
        if self.results.count():
            self.results.setCurrentRow(0)

    def _activate_current(self) -> None:
        current = self.results.currentItem()
        if current is None:
            return
        entry: PaletteItem = current.data(self._ITEM_ROLE)
        self.accept()
        run_palette_item(entry, schedule=asyncio.ensure_future)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt virtual
        if watched is self.search_input and event.type() == QEvent.Type.KeyPress:
            key = event.key()  # type: ignore[attr-defined]
            if key == Qt.Key.Key_Down and self.results.count():
                self.results.setCurrentRow(min(self.results.currentRow() + 1, self.results.count() - 1))
                return True
            if key == Qt.Key.Key_Up and self.results.count():
                self.results.setCurrentRow(max(self.results.currentRow() - 1, 0))
                return True
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(watched, event)
