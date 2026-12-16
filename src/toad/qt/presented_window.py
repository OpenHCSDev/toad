"""Every window Toad opens over its app window, presented as the screen's width class says.

`toad.screen_width.ScreenWidth` decides, from the app window's width in columns of its text:
NARROW (a phone, or a desktop window as narrow as one) fills the app window as a phone app's
page does, under a header whose ← goes back; WIDE floats a dialog no larger than its screen.
Textual's windows read the same class (its settings panel fills a narrow terminal).

The presentation is applied each time the window is shown, in `setVisible`, which `show`,
`open` and `exec` all reach, so a window has it by inheriting `PresentedWindow` and no caller
presents anything: a window opened from anywhere, and a window added later, is presented the
same way. `tools/qt_inherit_ratchet.py` fails a Qt dialog that does not inherit it.

Tristan, Android, 2026-11-18: Settings opened as a small floating dialog over the chat with one
line of its content showing, and the team window drew part of itself off screen.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import TypeGuard

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, Qt
from PySide6.QtWidgets import QBoxLayout, QDialog, QHBoxLayout, QLabel, QLayout, QListWidget, QWidget
from ui_theme.scheme import (
    AccentColour,
    BackgroundColour,
    FloatHoverToneColour,
    FloatToneColour,
    ForegroundColour,
    MutedColour,
    RuleColour,
)

from toad.qt.lines import QtLineRenderer
from toad.qt.menu import QtMenu
from toad.qt.metrics import UiGap
from toad.qt.tap_flash import QtTextButton
from toad.screen_width import ScreenWidth
from toad.window_presentation import BesideApp, FillsApp, WindowPresentation

def window_width(host: QWidget) -> ScreenWidth:
    """The width class of the window `host`: its width in columns of its font's text."""
    width = host.width() if host.isVisible() and host.width() > 0 else host.screen().availableGeometry().width()
    return ScreenWidth.of(width / max(1, host.fontMetrics().averageCharWidth()))


class QtWindowPresentation(WindowPresentation):
    """How Qt lays a window over the app window, for one width class."""

    @classmethod
    def present(cls, window: PresentedWindow, host: QWidget) -> None:
        """Apply this width class's flags, header and geometry."""
        window.layout().setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        window.setMinimumSize(0, 0)
        flags = cls.window_flags()
        if window.windowFlags() != flags:
            window.setWindowFlags(flags)
        window.page_header().setVisible(cls.shows_header())
        cls.place(window, host)

    @classmethod
    @abstractmethod
    def window_flags(cls) -> Qt.WindowType: ...

    @classmethod
    @abstractmethod
    def shows_header(cls) -> bool: ...

    @classmethod
    @abstractmethod
    def place(cls, window: QWidget, host: QWidget) -> None:
        """Size and place `window`; also run when the app window resizes or turns while it shows."""


class FilledWindow(QtWindowPresentation, FillsApp):
    """A phone app's page: exactly the app window's area, under the window's own ← header."""

    @classmethod
    def window_flags(cls) -> Qt.WindowType:
        return Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint

    @classmethod
    def shows_header(cls) -> bool:
        return True

    @classmethod
    def place(cls, window: QWidget, host: QWidget) -> None:
        window.setMaximumSize(host.size())
        window.setGeometry(QRect(host.mapToGlobal(QPoint(0, 0)), host.size()))


class FloatingWindow(QtWindowPresentation, BesideApp):
    """A desktop dialog centred over the app: at least half the app window wide and seven
    tenths as tall (more when its own size or its layout asks for more), never past its screen
    less the system's bars. Settings once floated at its layout's 228x165 hint over the chat."""

    least_width = 1 / 2
    least_height = 7 / 10

    @classmethod
    def window_flags(cls) -> Qt.WindowType:
        return Qt.WindowType.Dialog

    @classmethod
    def shows_header(cls) -> bool:
        return False

    @classmethod
    def place(cls, window: QWidget, host: QWidget) -> None:
        # The window's client area, inside the screen less its bars and the window's frame (as
        # thick as the app window's own).
        frame, inside = host.frameGeometry(), host.geometry()
        available = host.screen().availableGeometry().adjusted(
            inside.left() - frame.left(), inside.top() - frame.top(),
            inside.right() - frame.right(), inside.bottom() - frame.bottom())
        hint = window.sizeHint()
        width = min(available.width(), max(window.width(), hint.width(), int(host.width() * cls.least_width)))
        height = min(available.height(), max(window.height(), hint.height(), int(host.height() * cls.least_height)))
        placed = QRect(0, 0, width, height)
        placed.moveCenter(QRect(host.mapToGlobal(QPoint(0, 0)), host.size()).center())
        placed.moveLeft(max(available.left(), min(placed.left(), available.right() + 1 - width)))
        placed.moveTop(max(available.top(), min(placed.top(), available.bottom() + 1 - height)))
        window.setMaximumSize(available.size())
        window.setGeometry(placed)


class PresentedWindow(QDialog):
    """A dialog window opened over the app window. Its `setVisible` presents the window each
    time it is shown, and its header's ← and Android's back key close it as the dialog's own
    Close does."""

    _page_header: QWidget | None = None
    _presentation: type[QtWindowPresentation] | None = None
    _presentation_host: QWidget | None = None

    def presentation_host(self) -> QWidget:
        """The app window this window is opened over: its parent's window. A window is always
        opened over one, so a window built without a parent is refused when it is shown."""
        parent = self.parentWidget()
        if parent is None:
            raise TypeError(f"{type(self).__qualname__} is shown without the window it opens over "
                            "as its parent")
        # QWidget.window, not parent.window(): a conversation view names its scroll surface
        # `window` (the shared contract Textual also answers), shadowing the Qt method.
        return QWidget.window(parent)

    def page_header(self) -> QWidget:
        """The ← header a filled window shows above its content, built the first time."""
        if self._page_header is None:
            layout = self.layout()
            if not isinstance(layout, QBoxLayout):
                raise TypeError(f"{type(self).__qualname__} is a PresentedWindow without a box layout "
                                "for its page header")
            header = QWidget(self)
            row = QHBoxLayout(header)
            row.setContentsMargins(0, 0, 0, UiGap.normal)
            back = QtTextButton(header)
            back.setText("←")
            back.setToolTip("Back")
            back.setAutoRaise(True)
            back.clicked.connect(self.close)
            title = QLabel(self.windowTitle(), header)
            self.windowTitleChanged.connect(title.setText)
            row.addWidget(back)
            row.addWidget(title, 1)
            layout.insertWidget(0, header)
            self._page_header = header
        return self._page_header

    def _present_on_host(self, host: QWidget) -> None:
        """Apply the host's current width class, on show and while it changes."""
        self._presentation = QtWindowPresentation.for_width(window_width(host))
        self._presentation.present(self, host)

    def bind_window_renderer(self, renderer: QtLineRenderer) -> None:
        """Hook called once when this window attaches to its host's `QtLineRenderer`."""

    def setVisible(self, visible: bool) -> None:  # noqa: N802 (Qt override)
        if visible and not self.isVisible():
            host = self.presentation_host()
            if self._presentation_host is not host:
                host.installEventFilter(self)
                self._presentation_host = host
                # The window's own pop-up menu, drawn as the app window's is: a choice in
                # this window lists in it, inside this window (`QtMenuChoice`).
                host_menu = QtMenu.of(host)
                QtMenu(self, host_menu.renderer, host_menu.clock)
                self.bind_window_renderer(host_menu.renderer)
            self._present_on_host(host)
        super().setVisible(visible)

    def position_on_show(self) -> None:
        """OpenHCS's managed windows go near the cursor once shown; a presented window
        goes where its presentation places it over the app window."""
        self._presentation.place(self, self._presentation_host)

    def filter_list_controls(self) -> tuple[QWidget, QListWidget] | None:
        """Optional ``(input_widget, results_list)`` pair whose Up/Down/Escape keys navigate the list."""
        return None

    @staticmethod
    def dialog_theme_sheet(renderer: QtLineRenderer) -> str:
        """Unified dialog frame and button chrome for `PresentedWindow` subclasses."""
        fg = renderer.theme(ForegroundColour)
        surface = renderer.theme(FloatToneColour)
        hover = renderer.theme(FloatHoverToneColour)
        rule = renderer.theme(RuleColour)
        return (
            f"QDialog {{ background: {surface}; color: {fg}; }}"
            f"QLabel {{ color: {fg}; }}"
            f"QToolButton {{ background: transparent; color: {fg}; border: none;"
            f" border-radius: 4px; padding: 2px 6px; }}"
            f"QToolButton:hover, QToolButton:pressed {{ background: {hover}; }}"
            f"QPushButton {{ background: {surface}; color: {fg}; border: 1px solid {rule};"
            f" border-radius: 4px; padding: 4px 10px; }}"
            f"QPushButton:hover, QPushButton:pressed {{ background: {hover}; }}"
        )

    def paint_dialog_theme(self, renderer: QtLineRenderer) -> None:
        """Apply unified dialog background, label ink, and button chrome."""
        self.setStyleSheet(self.dialog_theme_sheet(renderer))

    def paint_filter_list_theme(self, renderer: QtLineRenderer) -> None:
        """Apply unified compact filter-list chrome: subtle row separators, hover/selection
        fill on `FloatHoverToneColour` with an `AccentColour` selection rail, and muted footer."""
        fg = renderer.theme(ForegroundColour)
        muted = renderer.theme(MutedColour)
        bg = renderer.theme(BackgroundColour)
        hover = renderer.theme(FloatHoverToneColour)
        rule = renderer.theme(RuleColour)
        accent = renderer.theme(AccentColour)
        row_rule = renderer.theme_rgba(RuleColour, 90)
        self.setStyleSheet(
            self.dialog_theme_sheet(renderer)
            + f"#toad-filter-input {{ background: {bg}; color: {fg}; placeholder-text-color: {muted};"
            f" border: 1px solid {rule}; border-radius: 4px; padding: 4px 8px; }}"
            f"#toad-filter-input:focus {{ border-color: {accent}; }}"
            f"#toad-filter-list {{ background: {bg}; color: {fg};"
            f" border: 1px solid {rule}; border-radius: 4px; padding: 0; outline: 0; }}"
            f"#toad-filter-list::item {{ padding: 4px 8px; border-bottom: 1px solid {row_rule}; }}"
            f"#toad-filter-list::item:hover {{ background: {hover}; }}"
            f"#toad-filter-list::item:selected {{ background: {hover}; color: {fg};"
            f" border-left: 2px solid {accent}; }}"
            f"#toad-filter-footer {{ color: {muted}; }}"
        )

    def _follows_host_geometry(self, watched: QObject, event: QEvent) -> TypeGuard[QWidget]:
        if watched is not self._presentation_host or not self.isVisible():
            return False
        return event.type() in (QEvent.Type.Resize, QEvent.Type.Move)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 (Qt override)
        """The app window resized or turned while this window shows: place it again.
        Dialogs exposing `filter_list_controls()` also route Up/Down/Escape from their input."""
        if self._presentation is not None and self._follows_host_geometry(watched, event):
            self._present_on_host(watched)
            # Changing Qt's window flags hides it; keep the existing dialog and draft open.
            super().setVisible(True)
        controls = self.filter_list_controls()
        if controls is not None and watched is controls[0] and event.type() == QEvent.Type.KeyPress:
            results = controls[1]
            key = event.key()  # type: ignore[attr-defined]
            if key == Qt.Key.Key_Down and results.count():
                results.setCurrentRow(min(results.currentRow() + 1, results.count() - 1))
                return True
            if key == Qt.Key.Key_Up and results.count():
                results.setCurrentRow(max(results.currentRow() - 1, 0))
                return True
            if key == Qt.Key.Key_Escape:
                self.reject()
                return True
        return super().eventFilter(watched, event)

    def keyPressEvent(self, event) -> None:  # noqa: N802 (Qt override)
        """Android's back key closes the window, as its ← and its Close do."""
        if event.key() == Qt.Key.Key_Back:
            event.accept()
            self.close()
            return
        super().keyPressEvent(event)
