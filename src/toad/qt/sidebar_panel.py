"""Qt sibling of Textual's `SideBarCollapsible`: a collapsible panel that stacks a
header row (title + collapse chevron) over a body widget, driven by the one shared
`SidebarState.panels_collapsed` owner so both frontends agree on which panel is
open.

Textual's `SideBarCollapsible.watch_collapsed` writes
`navigation.set_panel_collapsed(str(self.title), collapsed)` at
`widgets/side_bar.py:280`. Qt's `QtSidebarPanelFrame._on_header_clicked` writes
`state.toggle_panel_collapsed(self._spec.title)` at the same owner. One writer
contract, two frontends — the state can never disagree about a panel's open-ness.

The panel takes a `PanelSpec` (title, flex, default-collapsed, id) and a body
`QWidget`. The spec's title doubles as the key under
`SidebarState.panels_collapsed`, matching Textual, so a channel/thread/project
panel keyed by the same title stays in sync between frontends.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cached_property, partial

from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from pyqt_reactive.widgets.fitted_text import ElidedLine
from PySide6.QtCore import Qt, Signal
from PySide6.QtGui import QColor, QPalette
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from toad.client.panel_spec import PanelSpec
from toad.client.session_tracker import SidebarState
from toad.client.sidebar_filter import SidebarFilter, SidebarSearchField
from toad.client.sidebar_panels import (
    PanelEntries,
    PanelMenuModel,
    SidebarPanelCollapse,
    SidebarPanelColumn,
    SidebarPanelPage,
)
from toad.qt.action_shortcuts import ActionKeys
from toad.qt.hints import QtFocusHintSource
from toad.qt.lines import QtLineRenderer, ScaledThemeSurface
from toad.qt.menu import QtChoiceBox
from toad.qt.metrics import UiGap, scaled_px
from toad.qt.tap_flash import QtTextButton
from toad.search_actions import ClearSidebarSearchAction
from toad.qt.qt_types import hbox, vbox


class QtSidebarPanelFrame(ScaledThemeSurface, SidebarPanelCollapse, QFrame, metaclass=PyQtWidgetMeta):
    """A collapsible panel: header row + body container. The body visibility follows
    the shared `SidebarState.is_panel_collapsed(spec.title)` answer; a header tap
    toggles it through `set_panel_collapsed`. The frame itself holds no collapse
    state — one authority, which Textual's `SideBarCollapsible` also writes."""

    collapse_changed = Signal(bool)

    def __init__(self, spec: PanelSpec, body: QWidget, state: SidebarState, collapsed: bool,
                 parent: QWidget | None = None, *, header_controls: tuple[QWidget, ...] = (),
                 show_header: bool = True) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName(type(self).__name__)
        self._spec = spec
        self._state = state
        self._body = body
        self._show_header = show_header
        self._header = QWidget(self)
        self._header.setObjectName("QtSidebarPanelHeader")
        self._header.setCursor(Qt.CursorShape.PointingHandCursor)
        self._header.setVisible(show_header)
        self._chevron = QtTextButton(self._header)
        self._chevron.setAutoRaise(True)
        self._chevron.setArrowType(Qt.ArrowType.DownArrow)
        self._chevron.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._chevron.clicked.connect(self._toggle)
        # One text line square, as Textual's `▼` takes one cell: the title keeps the width.
        line = self.fontMetrics().lineSpacing()
        self._chevron.setFixedSize(line, line)
        self._chevron.setObjectName("QtSidebarPanelChevron")
        # The title elides before the header's control, as every sidebar text does.
        self._title = ElidedLine(spec.title)
        self._title.setParent(self._header)
        self._title.setObjectName("QtSidebarPanelTitle")
        self._title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        header_row = QHBoxLayout(self._header)
        self._header_row = header_row
        # `▼ Channels  Name ▾` as Textual's header row runs it: no inset, the chevron against
        # the title, one gap before the control.
        header_row.setContentsMargins(0, UiGap.tight, 0, UiGap.tight)
        header_row.setSpacing(0)
        header_row.addWidget(self._chevron)
        header_row.addWidget(self._title, 1)
        header_row.addSpacing(UiGap.tight)
        # The controls Textual's panel declares beside its title (`SideBar.Panel.header_control`),
        # such as the Channels panel's channel order or the Comms panel's relationship order.
        for control in header_controls:
            control.setParent(self._header)
            header_row.addWidget(control)
        self._body.setParent(self)
        outer = vbox(self)
        outer.addWidget(self._header)
        outer.addWidget(self._body, 1 if spec.flex else 0)
        self._header.mousePressEvent = self._header_press  # type: ignore[method-assign]
        self._show_collapsed(collapsed)

    @property
    def spec(self) -> PanelSpec:
        return self._spec

    @property
    def body(self) -> QWidget:
        return self._body

    @property
    def panel_title(self) -> str:
        return self._spec.title

    @property
    def panel_state(self) -> SidebarState:
        return self._state

    def is_collapsed(self) -> bool:
        return self.stored_collapsed(self._spec.collapsed)

    def present(self) -> None:
        """Re-read the shared collapse state; call after an external write (e.g. a
        Textual tab wrote through the same owner) so the Qt panel reflects it."""
        self._present_collapse()

    def set_collapsed_view(self, collapsed: bool) -> None:
        """Temporarily show expanded or collapsed without overwriting `SidebarState`."""
        self._show_collapsed(collapsed)

    def _header_press(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self._chevron.flash_tap()
            self._toggle()
        else:
            event.ignore()

    def _toggle(self) -> None:
        new_value = not self.is_collapsed()
        self.record_collapsed(new_value)
        self._present_collapse()
        self.collapse_changed.emit(new_value)

    def _present_collapse(self) -> None:
        self._show_collapsed(self.is_collapsed())

    def _show_collapsed(self, collapsed: bool) -> None:
        effective = collapsed and self._show_header
        self._body.setVisible(not effective)
        self._chevron.setArrowType(
            Qt.ArrowType.RightArrow if effective else Qt.ArrowType.DownArrow
        )

    def paint_theme(self, renderer: QtLineRenderer, *, scale: int = 100) -> None:
        """Apply `SidebarPanelCollapse` surface/ink roles, chevron contrast, and `ui.sidebar_chrome`."""
        surface = renderer.theme(self.panel_surface_colour)
        ink = renderer.theme(self.panel_foreground_colour)
        border = renderer.theme(SidebarSearchField.search_border_colour)
        QtLineRenderer.apply_sheet(
            self,
            f"QFrame#QtSidebarPanelFrame {{"
            f" background-color: {surface}; color: {ink}; border: none; }}"
            f"QWidget#QtSidebarPanelHeader {{"
            f" background-color: {surface}; color: {ink}; border: none;"
            f" border-top: 1px solid {border}; }}"
            f"QLabel {{ color: {ink}; background: transparent; }}"
            f"QToolButton#QtSidebarPanelChevron {{"
            f" color: {ink}; background: transparent; padding: 0px; border: none; }}",
        )
        line = max(scaled_px(14, scale), self.fontMetrics().lineSpacing())
        self._chevron.setFixedSize(line, line)
        pad_y = scaled_px(renderer.sidebar_chrome.panel_header_padding, scale)
        self._header_row.setContentsMargins(0, pad_y, 0, pad_y)


class QtSidebarSearch(ScaledThemeSurface, SidebarSearchField, QtFocusHintSource, QLineEdit, metaclass=PyQtWidgetMeta):
    """The sidebar's search input, as Textual's `SidebarSearch`: its text is the sidebar's
    `SidebarFilter` text, Escape clears it, and its colours come from `SidebarSearchField`."""

    def __init__(self, search: SidebarFilter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName(QtSidebarSearch.__name__)
        self.setPlaceholderText(self.search_placeholder)
        self.setText(search.text)
        self.textChanged.connect(search.set_text)

    @classmethod
    def apply_search_theme(
        cls,
        widget: QLineEdit,
        renderer: QtLineRenderer,
        object_name: str,
        *,
        scale: int = 100,
    ) -> None:
        """Apply the shared `SidebarSearchField` colour roles to any themed search `QLineEdit`."""
        cfg = renderer.sidebar_chrome
        bg = renderer.theme(cls.search_background_colour)
        fg = renderer.theme(cls.search_foreground_colour)
        placeholder = renderer.theme(cls.search_placeholder_colour)
        border = renderer.theme(cls.search_border_colour)
        focus_border = renderer.theme(cls.search_focus_border_colour)
        pad_y = scaled_px(cfg.search_padding_y, scale)
        pad_x = scaled_px(6, scale)
        border_w = scaled_px(1, scale)
        QtLineRenderer.apply_palette(widget, {QPalette.ColorRole.PlaceholderText: placeholder})
        QtLineRenderer.apply_sheet(
            widget,
            f"QLineEdit#{object_name} {{"
            f" background-color: {bg}; color: {fg}; placeholder-text-color: {placeholder};"
            f" border: {border_w}px solid {border}; border-radius: {cfg.search_radius}px;"
            f" padding: {pad_y}px {pad_x}px; }}"
            f"QLineEdit#{object_name}:focus {{"
            f" border: {border_w}px solid {focus_border}; }}",
        )

    def paint_theme(self, renderer: QtLineRenderer, *, scale: int = 100) -> None:
        """Apply the shared `SidebarSearchField` colour roles (matching Textual `SidebarSearch`)."""
        self.apply_search_theme(self, renderer, QtSidebarSearch.__name__, scale=scale)

    @property
    def search_text(self) -> str:
        return self.text()

    def show_search(self, text: str) -> None:
        self.setText(text)

    def answer_keys(self, keys: ActionKeys) -> None:
        """The field answers its declared keys while it has the focus, before a view holding
        the same key."""
        action = ClearSidebarSearchAction()
        keys.bind(self, action, lambda: action.apply(self), context=self)


class QtSidebarShell(ScaledThemeSurface, QWidget):
    """A sidebar's content, as Textual's `SideBar._compose_shell`: the search input over the
    sidebar's panels. The search writes the sidebar's `SidebarFilter`, which its panels match
    rows against. The channels sidebar's panels are a column of collapsibles
    (`QtSidebarPanels`); the thread sidebar's are one picked at a time (`QtPanelMenu`), as
    Textual's `ThreadSidebar` composes a `PanelMenu`."""

    def __init__(self, search: SidebarFilter, body: QWidget, keys: ActionKeys,
                 parent: QWidget | None = None, *, header_controls: tuple[QWidget, ...] = ()) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.search = search
        self._search_bar = QWidget(self)
        self._search_bar.setObjectName("SidebarSearchBar")
        self._search_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.search_input = QtSidebarSearch(search, self._search_bar)
        self.search_input.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.search_input.answer_keys(keys)
        search_row = QHBoxLayout(self._search_bar)
        self._search_row = search_row
        search_row.setContentsMargins(UiGap.tight, UiGap.tight, UiGap.tight, UiGap.tight)
        search_row.setSpacing(UiGap.tight)
        search_row.addWidget(self.search_input, 1)
        for control in header_controls:
            control.setParent(self._search_bar)
            search_row.addWidget(control, 0, Qt.AlignmentFlag.AlignVCenter)
        self.body = body
        body.setParent(self)
        layout = QVBoxLayout(self)
        self._layout = layout
        # No inset: Textual's sidebar content runs to the strip, and a narrow sidebar
        # needs every column for its names.
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._search_bar)
        layout.addWidget(body, 1)

    def paint_theme(self, renderer: QtLineRenderer, *, scale: int = 100) -> None:
        """Apply inherited sidebar search & panel colours and `ui.sidebar_chrome`."""
        pad = UiGap.tight.scaled(scale)
        self._search_row.setContentsMargins(pad, pad, pad, pad)
        self._search_row.setSpacing(pad)
        header_bg = renderer.theme(SidebarSearchField.search_header_tone)
        header_border = renderer.theme(SidebarSearchField.search_border_colour)
        divider = f" border-bottom: 1px solid {header_border};" if renderer.sidebar_chrome.show_search_divider else " border-bottom: none;"
        QtLineRenderer.apply_sheet(
            self._search_bar,
            f"QWidget#SidebarSearchBar {{"
            f" background-color: {header_bg};{divider} }}",
        )
        self.search_input.paint_theme(renderer, scale=scale)
        self.body.paint_theme(renderer, scale=scale)


class QtPanelEntries(PanelEntries["QtPanelEntry"]):
    """Qt sidebar entries carry their declared `PanelSpec` on `.spec`."""

    def entry_panel(self, entry: QtPanelEntry) -> PanelSpec:
        return entry.spec


class QtSidebarPanels(ScaledThemeSurface, QtPanelEntries, SidebarPanelColumn["QtPanelEntry"], QScrollArea, metaclass=PyQtWidgetMeta):
    """A scrolling column of collapsible panels, as Textual's `SidebarViewport` of
    `SideBarCollapsible`s, composed by the shared `SidebarPanelColumn`; each panel's open
    state is the sidebar's `SidebarState`."""

    def __init__(self, state: SidebarState, entries: Iterable[QtPanelEntry],
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName(QtSidebarPanels.__name__)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        column = QWidget(self)
        column.setWindowFlags(Qt.WindowType.Widget)
        column.setObjectName("QtSidebarPanelsHolder")
        self._column = QVBoxLayout(column)
        self._column.setContentsMargins(0, 0, 0, 0)
        self._column.setSpacing(0)
        self._state, self._holder = state, column
        entry_list = tuple(entries)
        self._show_headers = len(entry_list) > 1
        self.panels: tuple[QtSidebarPanelFrame, ...] = self.panel_frames(entry_list, state)
        for frame in self.panels:
            self._column.addWidget(frame, self._panel_stretch(frame))
            frame.collapse_changed.connect(partial(self._restretch_panel, frame))
        # A column with no open flex panel keeps its panels at the top.
        self._column.addStretch(0)
        self.setWidget(column)
        self._restretch_tail()

    def paint_theme(self, renderer: QtLineRenderer, *, scale: int = 100) -> None:
        """Paint the scroll host and every collapsible panel from `SidebarPanelCollapse`."""
        surface = renderer.theme(SidebarPanelCollapse.panel_surface_colour)
        ink = renderer.theme(SidebarPanelCollapse.panel_foreground_colour)
        self.setStyleSheet(
            f"QScrollArea#{QtSidebarPanels.__name__}, QWidget#QtSidebarPanelsHolder {{"
            f" background-color: {surface}; color: {ink}; border: none; }}"
        )
        for panel in self.panels:
            panel.paint_theme(renderer, scale=scale)

    def panel_frame(self, entry: QtPanelEntry, collapsed: bool) -> QtSidebarPanelFrame:
        controls = entry.header_controls()
        return QtSidebarPanelFrame(entry.spec, entry.widget, self._state, collapsed, self._holder,
                                   header_controls=controls,
                                   show_header=self._show_headers or bool(controls))

    def _panel_stretch(self, panel: QtSidebarPanelFrame) -> int:
        """An open flex panel owns a stretch slot (`claims_room`); collapsed, it is its
        header row, as Textual's `FlexSideBarCollapsible` is."""
        return int(self.claims_room(panel.spec, panel.is_collapsed()))

    def _restretch_panel(self, panel: QtSidebarPanelFrame, _collapsed: bool) -> None:
        self._column.setStretch(self._column.indexOf(panel), self._panel_stretch(panel))
        self._restretch_tail()

    def _restretch_tail(self) -> None:
        """The trailing stretch takes the room no open flex panel claims."""
        claimed = any(self._panel_stretch(panel) for panel in self.panels)
        self._column.setStretch(self._column.count() - 1, 0 if claimed else 1)


@dataclass(frozen=True, eq=False)
class QtPanelEntry:
    """One entry of a `QtPanelMenu` or a panel column: its panel spec, how its page's widget
    is built, the controls the page sets above it (Textual's `SideBar.Panel.header_control`),
    and what names it. The widget is built the first time something shows it: a viewed object
    lists one page per setting and the menu shows one at a time (`PanelMenuModel.page`)."""

    spec: PanelSpec
    build: Callable[[], QWidget]
    controls: tuple[QWidget, ...]
    identity: object
    controls_of: Callable[[QWidget], tuple[QWidget, ...]] | None = None

    @classmethod
    def of(cls, spec: PanelSpec, widget: QWidget, controls: tuple[QWidget, ...], identity: object) -> QtPanelEntry:
        """An entry over a widget that already exists: a pane's own panels."""
        return cls(spec, lambda: widget, controls, identity)

    @cached_property
    def widget(self) -> QWidget:
        return self.build()

    def header_controls(self) -> tuple[QWidget, ...]:
        """Header controls for this entry, resolved lazily when `controls_of` derives them from `widget`."""
        return self.controls_of(self.widget) if self.controls_of is not None else self.controls

    def built(self) -> bool:
        return "widget" in vars(self)

    def release_page(self) -> None:
        """The view this entry's page edited is no longer bound."""
        if self.built():
            self.widget.release_page()


class QtPanelPage(SidebarPanelPage[QtPanelEntry], QWidget, metaclass=PyQtWidgetMeta):
    """A sidebar page owns the column containing its original body and inline forms."""

    def __init__(self, entry: QtPanelEntry, parent: QWidget) -> None:
        super().__init__(parent)
        self.init_panel_page(entry)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName(QtPanelPage.__name__)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(0)


class QtPanelMenu(ScaledThemeSurface, QtPanelEntries, PanelMenuModel[QtPanelEntry, QtPanelPage], QWidget, metaclass=PyQtWidgetMeta):
    """The thread sidebar's panels, one shown at a time and picked from a compact list, as
    Textual's `PanelMenu`: the entries are the viewed object's, the pick opens on the entry
    the sidebar's `SidebarState` remembers, and each page holds its controls over its panel."""

    def __init__(self, navigation: SidebarState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName(QtPanelMenu.__name__)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.navigation = navigation
        self.entries = ()
        self.pages = {}
        self.picker = QtChoiceBox(self)
        self.picker.setObjectName("QtPanelMenuPicker")
        self.picker.currentIndexChanged.connect(self._picked)
        self._controls_row = QHBoxLayout()
        self._controls_row.setContentsMargins(0, 0, 0, 0)
        self._controls_row.setSpacing(UiGap.tight)
        header = hbox(spacing=UiGap.tight)
        header.addWidget(self.picker, 1)
        header.addLayout(self._controls_row)
        self.stack = QStackedWidget(self)
        self.stack.setObjectName("QtPanelMenuStack")
        self.stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        layout = vbox(self)
        layout.addLayout(header)
        layout.addWidget(self.stack, 1)

    def paint_theme(self, renderer: QtLineRenderer, *, scale: int = 100) -> None:
        """Paint the panel picker, popup list, and stacked host from inherited sidebar roles."""
        surface = renderer.theme(SidebarPanelCollapse.panel_surface_colour)
        ink = renderer.theme(SidebarPanelCollapse.panel_foreground_colour)
        bg = renderer.theme(SidebarSearchField.search_background_colour)
        border = renderer.theme(SidebarSearchField.search_border_colour)
        focus_border = renderer.theme(SidebarSearchField.search_focus_border_colour)
        pad_y = scaled_px(renderer.sidebar_chrome.picker_padding_y, scale)
        pad_x = scaled_px(8, scale)
        border_w = scaled_px(1, scale)
        QtLineRenderer.apply_sheet(
            self,
            f"QWidget#{QtPanelMenu.__name__}, QStackedWidget#QtPanelMenuStack, QWidget#{QtPanelPage.__name__} {{"
            f" background-color: {surface}; color: {ink}; border: none; }}"
            f"QLabel {{ color: {ink}; background: transparent; }}"
            + renderer.combo_box_sheet(
                "QComboBox#QtPanelMenuPicker",
                bg=bg,
                fg=ink,
                border=border,
                focus_border=focus_border,
                pad_y=pad_y,
                pad_x=pad_x,
                border_w=border_w,
            ),
        )

    def entry_identity(self, entry: QtPanelEntry) -> object:
        return entry.identity

    def show_entries(self, entries: tuple[QtPanelEntry, ...]) -> None:
        """List these entries and open the remembered one. A page is the entry's controls
        over its widget; widgets of entries listed again keep their state."""
        self.picker.blockSignals(True)
        self.picker.clear()
        for entry in self.pages:
            if not entry.built():
                continue
            for widget in (entry.widget, *entry.header_controls()):
                widget.hide()
                widget.setParent(self)
        for page in self.pages.values():
            self.stack.removeWidget(page)
            page.deleteLater()
        self.pages = {}
        self.entries = entries
        for entry in entries:
            self.picker.addItem(entry.spec.title)
        self.picker.setCurrentIndex(entries.index(self.initial_entry()))
        if self.isVisible():
            self.show_entry(self.entries[self.picker.currentIndex()])
        self.picker.blockSignals(False)

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        index = self.picker.currentIndex()
        if 0 <= index < len(self.entries) and self.entries[index] not in self.pages:
            self.show_entry(self.entries[index])

    def add_configuration_forms(self, panel: PanelSpec, forms: tuple[QWidget, ...]) -> None:
        """Keep the existing destination and embed the original forms beneath its body."""
        page = self.page(self.configuration_entry(panel))
        for form in forms:
            form.setParent(page)
            page.column.addWidget(form)
            form.show()

    def realize_page(self, entry: QtPanelEntry) -> QtPanelPage:
        page = QtPanelPage(entry, self.stack)
        entry.widget.setParent(page)
        page.column.addWidget(entry.widget, 1)
        entry.widget.show()
        self.stack.addWidget(page)
        return page

    def _show_header_controls(self, entry: QtPanelEntry) -> None:
        while self._controls_row.count():
            item = self._controls_row.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.hide()
        for control in entry.header_controls():
            control.setParent(self)
            self._controls_row.addWidget(control)
            control.show()

    def show_entry(self, entry: QtPanelEntry) -> None:
        page = self.page(entry)
        self._show_header_controls(entry)
        self.stack.setCurrentWidget(page)

    def select_identity(self, identity: object) -> bool:
        """Select the entry carrying ``identity`` if present, showing and remembering it."""
        for index, entry in enumerate(self.entries):
            if entry.identity == identity:
                if self.picker.currentIndex() == index:
                    self.show_entry(entry)
                    self.remember_entry(entry)
                else:
                    self.picker.setCurrentIndex(index)
                return True
        return False

    def _picked(self, index: int) -> None:
        entry = self.entries[index]
        self.show_entry(entry)
        self.remember_entry(entry)
