"""Qt's one pop-up menu: renders a tuple of toolkit-neutral MenuEntry rows as
`[bold key] [label / description]`, matching the Textual `Menu` widget's row structure.

A single widget renders every pop-up Toad opens (the application menu, a message's and a
sidebar row's held/right-click menu, the bus-connect choices, a sort choice), so they share
rendering, placement, dismissal and click handling, and the only thing that differs is
which MenuEntry tuple each one supplies and where it was asked for.

It floats: a child of the window placed over the window's content and outside every layout,
so opening or closing it moves nothing underneath. It is not a top-level window (a QMenu or
a `Qt.Popup`): on Qt for Android every QWindow needs its own EGL surface, and a second one
deadlocks the compositor.

Every window Toad opens has one (the app window's, and each `PresentedWindow`'s), and every
pick-one-of-N in Toad Qt lists its choices in it: `QtMenuChoice` opens a combo box's list
here instead of in QComboBox's own pop-up window, and pyqt-reactive's forms build it
too (`QtChoiceBox`, and the declared editors `QtMenuChoicesEditor` and `QtMenuEnumEditor`).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from enum import Enum
from functools import partial

from pyqt_reactive.forms.declared_editors import QtChoicesEditor, QtEnumEditor
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.fitted_text import ElidedLine
from pyqt_reactive.widgets.no_scroll_spinbox import NoScrollComboBox
from PySide6.QtCore import QEvent, QObject, QRect, QSize, Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from python_introspect import AnnotationChoices
from ui_theme.clock import AnimationClock
from ui_theme.effects import POPUP_ENTER
from ui_theme.scheme import (
    FloatHoverToneColour,
    FloatToneColour,
    MutedColour,
    RuleColour,
)

from toad.client import platform as toad_platform
from toad.client.block_menu import BlockMenu
from toad.client.input_modality import InputModality
from toad.client.menu_entry import MenuEntry, MenuRowDisplay
from toad.qt.hints import QtSingleHintTarget
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap, delete_layout_widgets
from toad.qt.widget_animation import WidgetTransition
from toad.qt.qt_types import hbox
from toad.settings_schema import ContextMenuSettings


def platform_input() -> type[InputModality]:
    """Read the host platform's declared input modality (touch on Android, keys elsewhere)."""
    return toad_platform.host.input_modality


class QtMenuRow(QtSingleHintTarget, QWidget, metaclass=PyQtWidgetMeta):
    """One menu row: a bold key column (when the menu's modality shows keys) and a label
    column that fills the rest. Under touch the description is a second line elided to the
    row's width; under keys it follows the label. A click fires the entry's action; the
    whole row is the clickable target, so a fat-fingered tap on the phone still counts.

    The labels are laid over a QPushButton. A QFrame row whose own area was the target, with
    wrapping text (QLabel word wrap, then WrappedText), was tried (2026-11-18): after the
    panel opened over two tabs, qasync's loop ran no callbacks once the window closed, and
    this button row did not. The cause inside the QFrame row is not established."""

    def activate_hint_target(self) -> object:
        return self._fire()

    def __init__(self, entry: MenuEntry, menu: MenuRowDisplay, chosen: Callable[[MenuEntry], None],
                 parent: QWidget | None = None, *, separated: bool = False,
                 settings: ContextMenuSettings = ContextMenuSettings()) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setObjectName("toad-menu-row")
        separated = separated and settings.separators
        self._separated = separated
        if separated:
            self.setProperty("separated", True)
        self._entry = entry
        self._chosen = chosen
        self._button = QPushButton(self)
        self._button.setFlat(True)
        self._button.clicked.connect(self._fire)
        outer = hbox(self)
        outer.addWidget(self._button, 1)
        inner = QHBoxLayout(self._button)
        self._inner = inner
        pad_y = settings.row_padding
        inner.setContentsMargins(UiGap.frame, pad_y, UiGap.frame, pad_y)
        inner.setSpacing(UiGap.frame)
        if keys := menu.row_keys(entry):
            key = QLabel(keys, self._button)
            key.setStyleSheet("font-weight: bold;")
            key.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            inner.addWidget(key)
        text = QVBoxLayout()
        text.setSpacing(0)
        text.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        self.label = ElidedLine(menu.row_text(entry))
        self.label.setParent(self._button)
        if entry.inherited:
            self.label.setObjectName("toad-menu-inherited")
        text.addWidget(self.label)
        if subtext := menu.row_subtext(entry):
            description = ElidedLine(subtext)
            description.setParent(self._button)
            description.setObjectName("toad-menu-description")  # muted (`QtMenu.paint`)
            text.addWidget(description)
        inner.addLayout(text, 1)
        if entry.children:
            arrow = QLabel("▸", self._button)
            arrow.setObjectName("toad-menu-submenu-arrow")
            arrow.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            inner.addWidget(arrow)
        tip = entry.tooltip or entry.description
        if tip:
            self.setToolTip(tip)
        # The row is as tall as its lines need, as the layout measures them (each line's own
        # minimum, margins included), never less than a touch target. An explicit minimum
        # overrides the layout's own: one summed from line spacing gave each line 12 px of a
        # 17 px font and cut every descender on the phone (`qt_drive menu_text`).
        height = inner.totalMinimumSize().height()
        row_height = max(menu.input_modality.resolved_row_height(settings.touch_row_height), height)
        self._button.setMinimumHeight(row_height)
        self.setMinimumHeight(row_height + (1 if separated else 0))
        self.inline_button: QPushButton | None = None
        for inline in entry.inline_actions:
            btn = QPushButton(inline.label, self)
            btn.setObjectName("toad-menu-inline-action")
            btn.setFlat(True)
            if inline.tooltip:
                btn.setToolTip(inline.tooltip)
            btn.setFixedSize(row_height, row_height)
            btn.clicked.connect(partial(self._fire_inline, inline))
            outer.addWidget(btn)
            self.inline_button = btn

    @classmethod
    def add_rows(
        cls,
        layout: QVBoxLayout,
        entries: Sequence[MenuEntry],
        menu: MenuRowDisplay,
        chosen: Callable[[MenuEntry], None],
        parent: QWidget,
        *,
        settings: ContextMenuSettings = ContextMenuSettings(),
        show: bool = False,
    ) -> None:
        """Populate ``layout`` with one ``QtMenuRow`` per entry, separated by slim 1px rules
        between adjacent cells and flush on the last row."""
        last = len(entries) - 1
        for index, entry in enumerate(entries):
            row = cls(entry, menu, chosen, parent=parent, separated=index < last, settings=settings)
            layout.addWidget(row)
            if show:
                row.show()

    @staticmethod
    def row_stylesheet(renderer: QtLineRenderer, modality: type[InputModality]) -> str:
        """Shared row chrome for `QtMenu` and `QtViewActions`: flat rows, slim 1px horizontal
        cell separators tinted from `RuleColour`, hover/pressed fill, and muted metadata."""
        hover = renderer.theme(FloatHoverToneColour)
        muted = renderer.theme(MutedColour)
        separator = renderer.theme_rgba(RuleColour, 115)
        return (
            f'#toad-menu-row[separated="true"] {{ border-bottom: 1px solid {separator}; }}'
            "#toad-menu-row QPushButton { background: transparent; border: none; border-radius: 0;"
            " padding: 0; text-align: left; }"
            "#toad-menu-row QPushButton#toad-menu-inline-action { text-align: center; padding: 0px 6px; }"
            + modality.hover_or_pressed("#toad-menu-row QPushButton", f"background: {hover};")
            + f"#toad-menu-description, #toad-menu-submenu-arrow {{ color: {muted}; }}"
            + f"#toad-menu-inherited {{ color: {muted}; font-style: italic; }}"
        )

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt virtual method name
        """Report the inner layout's width (`QPushButton.sizeHint` ignores child layouts,
        which otherwise clamped `QtMenu.place` to its minimum width and truncated desktop rows)."""
        inner = self._inner.sizeHint()
        inline_w = self.inline_button.sizeHint().width() if self.inline_button is not None else 0
        sep = 1 if self._separated else 0
        return QSize(
            inner.width() + inline_w,
            max(super().sizeHint().height(), self._button.minimumHeight() + sep, inner.height() + sep),
        )

    def _fire(self) -> None:
        self._chosen(self._entry)

    def _fire_inline(self, inline) -> None:
        self._chosen(MenuEntry(label=inline.label, run=inline.run))


class MenuReveal(WidgetTransition):
    """Unfold `QtMenu` from its anchor edge on the shared `AnimationClock` (`POPUP_ENTER`)."""

    MIN_FRACTION = 0.25

    def __init__(self, menu: QtMenu) -> None:
        self.menu = menu
        self.target = QRect()
        self.from_bottom = False
        self.animation = None
        self.bind_widget(menu, menu.clock)

    def stop(self) -> None:
        if self.animation is not None:
            self.animation.stop()
            self.animation = None

    def start(self, target: QRect, *, from_bottom: bool) -> None:
        self.stop()
        self.target = target
        self.from_bottom = from_bottom
        if not self.menu.clock.enabled or target.height() <= 0:
            self.menu.setGeometry(target)
            return
        self.apply_amount(0.0)
        self.start_transition(self.menu.clock, POPUP_ENTER)

    def apply_amount(self, amount: float) -> None:
        fraction = self.MIN_FRACTION + (1.0 - self.MIN_FRACTION) * amount
        height = max(1, round(self.target.height() * fraction))
        top = self.target.bottom() + 1 - height if self.from_bottom else self.target.top()
        self.menu.setGeometry(self.target.left(), top, self.target.width(), height)

    def land(self) -> None:
        self.animation = None
        self.menu.setGeometry(self.target)


class QtMenu(BlockMenu, QFrame):
    """The window's pop-up menu: one surface of MenuEntry rows floating over the window's
    content (see the module docstring for why it is a child widget). `show_entries` lists
    the rows and places the menu at the `anchor` it was asked from: under it, or above it
    where there is no room below, kept inside the window. A tap outside the menu closes it
    and does nothing else (the press and its release are eaten), as does Escape; Back closes
    it through the window's `go_back`. A choice closes it and runs the entry.

    Its chrome is one surface: the theme's float tone, one rule-coloured border, the rows
    flat on it, the float hover tone under a finger or the pointer (`paint`)."""

    #: The widest a menu draws, in pixels; a phone's narrower window caps it first, and
    #: the rows elide within whichever is narrower.
    WIDEST = 420

    def __init__(self, window: QWidget, renderer: QtLineRenderer, clock: AnimationClock) -> None:
        super().__init__(window)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("toad-menu")
        self.input_modality = platform_input()
        self.menu_settings = ContextMenuSettings()
        self.renderer = renderer
        self.clock = clock
        self._anchor = QRect()
        self._opens_above = False
        self._target_geometry = QRect()
        self._eating_release = False
        self._stack: list[tuple[tuple[MenuEntry, ...], QRect]] = []
        self._current_entries: tuple[MenuEntry, ...] = ()
        # The combo box whose choices the rows are (`show_choices`); the menu itself while
        # they are anything else.
        self._choices_of: QWidget = self
        self._rows = QWidget()
        self._rows.setObjectName("toad-menu-rows")
        self._layout = QVBoxLayout(self._rows)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(0)
        self._scroll = QScrollArea(self)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._rows)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(1, 1, 1, 1)  # 1px: inside the border
        outer.setSpacing(0)
        outer.addWidget(self._scroll)
        self._reveal = MenuReveal(self)
        self.hide()
        renderer.themed(self, partial(self.paint, renderer))

    @classmethod
    def of(cls, widget: QWidget) -> QtMenu:
        """The pop-up menu of the window `widget` is in: the window's own direct child."""
        return QWidget.window(widget).findChild(cls, "toad-menu", Qt.FindChildOption.FindDirectChildrenOnly)

    @staticmethod
    def anchor_in(widget: QWidget, rect: QRect) -> QRect:
        """`rect` in `widget`'s coordinates mapped to its window, as `show_entries` takes an anchor."""
        return QRect(widget.mapTo(QWidget.window(widget), rect.topLeft()), rect.size())

    @classmethod
    def anchor_of(cls, widget: QWidget) -> QRect:
        """`widget`'s rectangle in its window, as `show_entries` takes an anchor."""
        return cls.anchor_in(widget, widget.rect())

    def paint(self, renderer: QtLineRenderer) -> None:
        """One surface in the renderer's theme: the float tone (a tier above what it floats
        over) and one rule-coloured border; rows flat on it with slim horizontal separators,
        the float hover tone under a finger or the pointer; descriptions muted."""
        modality = toad_platform.host.input_modality
        self.setStyleSheet(
            f"#toad-menu {{ background: {renderer.theme(FloatToneColour)};"
            f" border: 1px solid {renderer.theme(RuleColour)};"
            f" border-radius: {renderer.list_chrome.border_radius}px; }}"
            "#toad-menu QScrollArea, #toad-menu-rows { background: transparent; border: none; }"
            "#toad-menu QSpinBox::up-button, #toad-menu QSpinBox::down-button { width: 0px; border: none; }"
            + renderer.form_controls_sheet()
            + QtMenuRow.row_stylesheet(renderer, modality)
        )

    def show_entries(self, entries: Iterable[MenuEntry], anchor: QRect | None = None) -> None:
        """Replace the rows with ``entries`` and show the menu at ``anchor`` (a rectangle in
        the window's coordinates: the button or the pressed point that asked for it), or at
        the top of the window with none. A selection runs the entry's action and dismisses
        the menu; a submenu entry drills in with a Back row inside this same surface."""
        self._stack.clear()
        self._present_entries(tuple(entries), anchor if anchor is not None else QRect())

    def _present_entries(self, entries: tuple[MenuEntry, ...], anchor: QRect) -> None:
        was_visible = self.isVisible()
        self._choices_of = self
        self._current_entries = entries
        delete_layout_widgets(self._layout)
        QtMenuRow.add_rows(
            self._layout, entries, self, self._chose, self._rows,
            settings=self.menu_settings, show=True,
        )
        self._layout.invalidate()
        self._layout.activate()
        self._anchor = anchor
        self.place()
        self.show()
        self.raise_()
        if not was_visible:
            self._reveal.start(self._target_geometry, from_bottom=self._opens_above)
        QApplication.instance().installEventFilter(self)

    def _pop_submenu(self) -> None:
        if not self._stack:
            self.hide()
            return
        previous, anchor = self._stack.pop()
        self._present_entries(previous, anchor)

    def show_panel(
        self,
        title: str,
        content: QWidget,
        *,
        back: Callable[[], None] | None = None,
        anchor: QRect | None = None,
    ) -> None:
        """Show a nested inline control panel inside this same floating menu surface (with an
        optional Back row returning to the parent menu)."""
        self._choices_of = self
        delete_layout_widgets(self._layout)
        if back is not None:
            back_entry = MenuEntry(label=f"← {title}", run=back, description="Back to menu")
            back_row = QtMenuRow(
                back_entry, self, lambda e: e.run(), parent=self._rows,
                separated=True, settings=self.menu_settings,
            )
            self._layout.addWidget(back_row)
            back_row.show()
        content.setParent(self._rows)
        self._layout.addWidget(content)
        content.show()
        self._layout.invalidate()
        self._layout.activate()
        self._anchor = anchor if anchor is not None else QRect()
        self.place()
        self.show()
        self.raise_()
        QApplication.instance().installEventFilter(self)

    def show_choices(self, box: QComboBox, entries: Iterable[MenuEntry]) -> None:
        """List `box`'s choices as `entries`, under it."""
        self.show_entries(entries, self.anchor_of(box))
        self._choices_of = box

    @classmethod
    def close_choices(cls, box: QComboBox) -> None:
        """Close the menu of `box`'s window if it lists `box`'s choices; whatever else it shows
        stays. A box hidden outside any window with a menu (before it is laid out, or as its
        window goes) has no list open anywhere."""
        for menu in QWidget.window(box).findChildren(cls, "toad-menu", Qt.FindChildOption.FindDirectChildrenOnly):
            if menu._choices_of is box:
                menu.hide()

    def place(self) -> None:
        """Under the anchor (or above it, where there is more room there and too little
        below), inside the window by a frame gap, WIDEST wide or the window's width, as
        tall as its rows within the room it has; it scrolls only when they do not fit."""
        window = self.parentWidget()
        area = window.rect().adjusted(UiGap.frame, UiGap.frame, -UiGap.frame, -UiGap.frame)
        margins = self.layout().contentsMargins()
        content_w = self._rows.sizeHint().width() + margins.left() + margins.right() + 2
        if area.width() <= self.WIDEST:
            width = min(area.width(), max(min(area.width(), 200), content_w))
        else:
            max_w = max(self.WIDEST, int(area.width() * 0.65))
            width = min(area.width(), max(160, min(content_w, max_w)))
        wanted = self._rows.sizeHint().height() + margins.top() + margins.bottom()
        anchor = self._anchor
        self._opens_above = False
        if not anchor.isValid():
            geometry = QRect(area.left() + (area.width() - width) // 2, area.top(), width, min(wanted, area.height()))
        else:
            below, above = area.bottom() - anchor.bottom(), anchor.top() - area.top()
            x = max(area.left(), min(anchor.left(), area.right() + 1 - width))
            if wanted <= below or below >= above:
                geometry = QRect(x, anchor.bottom() + 1, width, min(wanted, below))
            else:
                self._opens_above = True
                height = min(wanted, above)
                geometry = QRect(x, anchor.top() - height, width, height)
        self._scroll.setVerticalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff if geometry.height() >= wanted
            else Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._target_geometry = geometry
        self.setGeometry(geometry)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802 - Qt virtual method name
        kind = event.type()
        if watched is self.parentWidget() and kind == QEvent.Type.Resize and self.isVisible():
            self.place()
            return False
        if self._eating_release:
            if kind in (QEvent.Type.MouseButtonRelease, QEvent.Type.MouseButtonDblClick):
                self._eating_release = False
                QApplication.instance().removeEventFilter(self)
                return True
            return kind == QEvent.Type.MouseMove
        if not self.isVisible():
            return False
        if kind == QEvent.Type.MouseButtonPress and not self.geometry().contains(
                self.parentWidget().mapFromGlobal(event.globalPosition().toPoint())):
            self._eating_release = True
            self.hide()
            return True
        if kind == QEvent.Type.ShortcutOverride and event.key() == Qt.Key.Key_Escape:
            # Escape is the open menu's: no shortcut bound to it (the composer's dismiss) runs,
            # and the key press that follows comes here and closes the menu.
            event.accept()
            return True
        if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            if self._stack:
                self._pop_submenu()
            else:
                self.hide()
            return True
        return False

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt virtual method name
        """Closed: the app stops passing its events here, unless the outside tap that
        closed it still has its release to eat."""
        self._reveal.stop()
        if not self._eating_release:
            QApplication.instance().removeEventFilter(self)
        super().hideEvent(event)

    def _chose(self, entry: MenuEntry) -> None:
        if entry.children:
            self._stack.append((self._current_entries, self._anchor))
            back = MenuEntry(label=f"← {entry.label}", run=self._pop_submenu)
            self._present_entries((back, *entry.children), self._anchor)
            return
        if entry.run == self._pop_submenu:
            self._pop_submenu()
            return
        self.hide()
        entry.run()


class QtMenuChoice:
    """Pick one of several choices: listed before a QComboBox class, it opens the combo box's
    list in its window's pop-up menu (`QtMenu`), never in a window of its own, on every
    platform. Every pick-one-of-N in Toad Qt is a member: `QtChoiceBox`, and pyqt-reactive's
    declared editors `QtMenuChoicesEditor` and `QtMenuEnumEditor`.

    QComboBox opens its list in a top-level pop-up window. On Qt for Android every window
    gets its own EGL surface, and the first paint of one aborts the app ("Failed to acquire
    deadlock protector for QAndroidPlatformOpenGLWindow::eglSurface()": Tristan's Pixel 8a,
    2026-12-02, opening a settings drop-down). The window's menu opens inside the window, so
    nothing makes a surface, and its rows scroll by finger like every scroll area.

    A tap opens the list when the finger lifts, as Toad's buttons act, so a drag that starts
    on the box scrolls the page under it instead of opening it. A pick sets the current index
    and emits `activated`, as QComboBox's own list does; the keys that open QComboBox's list
    (F4, Alt+Down, Space) open this one through `showPopup`.

    It is a mixin, not a QComboBox subclass: a class with two Python subclasses of QComboBox
    among its bases has its `paintEvent` entered while it is already painting (Shiboken's
    diamond; "QPainter::begin: A paint device can only be painted by one painter at a time",
    then a crash in `QWindowsStyle::drawComplexControl` for pyqt-reactive's placeholder)."""

    def choice_entries(self) -> tuple[MenuEntry, ...]:
        """One row per item, its text as the label."""
        return tuple(MenuEntry(label=self.itemText(index), run=partial(self.pick, index))
                     for index in range(self.count()))

    def pick(self, index: int) -> None:
        """Choose item `index`, as a tap on it in QComboBox's own list does."""
        self.setCurrentIndex(index)
        self.activated.emit(index)
        self.textActivated.emit(self.itemText(index))

    def showPopup(self) -> None:
        QtMenu.of(self).show_choices(self, self.choice_entries())

    def hidePopup(self) -> None:
        QtMenu.close_choices(self)

    def mousePressEvent(self, event) -> None:
        """QComboBox opens its list on the press; this one waits for the tap to end."""
        event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.showPopup()
        event.accept()


class QtChoiceBox(QtMenuChoice, NoScrollComboBox):
    """Toad's combo box: every choice Toad builds itself (the panel picker, the Settings
    scope, the transfer forms), and every pyqt-reactive form's choice field (`ChoiceBox`),
    with pyqt-reactive's placeholder and inherited-value preview."""


class QtMenuChoicesEditor(QtMenuChoice, QtChoicesEditor, shows=(AnnotationChoices,)):
    """A declared form's choice editor, its list in the window's menu. Shown below
    pyqt-reactive's editor for the same declaration, it is the one the form builds."""


class QtMenuEnumEditor(QtMenuChoice, QtEnumEditor, shows=(Enum,)):
    """A declared form's enum editor, its list in the window's menu."""
