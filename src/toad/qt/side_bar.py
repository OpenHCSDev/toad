"""Qt's sidebar surfaces and the chrome that places them, over the shared sidebar owners.

Each class here inherits the toolkit-neutral owner its Textual sibling inherits, so the two
frontends cannot draw a sidebar differently at the same viewport:

- ``QtWorkspaceChrome`` ↔ ``WorkspaceChrome``: ``SidebarChromeArrangement`` resolves where the
  conversation and every presented sidebar go through the one ``SidebarLayout``.
- ``QtSideBar`` ↔ ``SideBar``: ``SidebarSurface`` owns the placement role, the extent and
  placement-action writes, and where the toggle strip, resize handle and content sit.
- ``QtSideBarToggle`` ↔ ``SideBarToggle``: ``SidebarToggleFace`` draws the edge's toggle text.
- ``QtSidebarSlider`` ↔ ``SidebarSlider``: ``SidebarExtentTrack`` owns the "40% ──●──" track.
- ``QtSidebarAction`` ↔ ``SidebarAction``: ``PlacementControl`` is what the placement-action
  family presents.

Geometry is resolved in cells, as Textual resolves it; the chrome maps a cell to the window
font's character box so a phone and a desktop window split the same way a terminal of the
same column count does.
"""

from __future__ import annotations

from collections.abc import Callable
from math import ceil

from PySide6.QtCore import QPoint, QPointF, QRect, QTimer, Qt
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPalette
from PySide6.QtWidgets import QGridLayout, QLabel, QStyle, QStyleOption, QVBoxLayout, QWidget
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from textual.geometry import Offset, Region, Size
from toad.client import platform as toad_platform
from toad.client.application import ClientApplication
from toad.client.theme_tones import SidebarHeaderToneColour, SidebarSearchBorderToneColour
from toad.sidebar_arrangement import (
    PlacedSidebar,
    SidebarLayout,
    StoredSidebarLayout,
)
from ui_theme.clock import AnimationClock
from ui_theme.effects import SIDEBAR_ENTER, SIDEBAR_EXIT

from toad.motion import TransitionTarget
from toad.qt.hints import QtSingleHintTarget
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap, drain_layout_items, scaled_px
from toad.pointer_gesture import NO_GESTURE, Gesture, GestureControl, PressedGesture
from toad.sidebar_layout import (
    PlacementControl,
    SidebarChromeArrangement,
    SidebarExtentTrack,
    SidebarFoldGrip,
    SidebarPlacementAction,
    SidebarResizeGrip,
    SidebarSurface,
    SidebarToggleFace,
)
from toad.qt.tap_flash import QtTextButton
from toad.sidebar_placement import HeightSidebarEdge, SidebarPlacement, WidthSidebarEdge

def cells_to_pixels(region: Region, cells: Size, pixels: QRect) -> QRect:
    """``region`` (in a ``cells``-sized grid) as a rectangle of ``pixels``: each cell edge maps
    proportionally, so the regions tile the pixel rectangle with no remainder strip."""
    def x(column: int) -> int:
        return pixels.x() + column * pixels.width() // max(1, cells.width)

    def y(row: int) -> int:
        return pixels.y() + row * pixels.height() // max(1, cells.height)

    left, top = x(region.x), y(region.y)
    return QRect(left, top, x(region.right) - left, y(region.bottom) - top)


class QtSidebarAction(PlacementControl, QtTextButton, metaclass=PyQtWidgetMeta):
    """One arrow or Float/Push as a Qt button; the placement-action family presents it."""

    def __init__(self, action: SidebarPlacementAction, surface: QtSideBar) -> None:
        super().__init__(surface)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.action = action
        self.setText(action.label)
        self.setAutoRaise(True)
        self.clicked.connect(lambda: surface.apply_placement_action(action))

    def set_shown(self, shown: bool) -> None:
        self.setVisible(shown)

    def set_label(self, label: str) -> None:
        self.setText(label)

    def set_tooltip(self, tooltip: str) -> None:
        self.setToolTip(tooltip)


class QtSidebarSlider(SidebarExtentTrack, QLabel, metaclass=PyQtWidgetMeta):
    """The extent slider: the shared track drawn in the label's width of track cells; a press
    or drag picks the value under the pointer."""

    def __init__(self, surface: QtSideBar) -> None:
        super().__init__(surface)
        self.setWindowFlags(Qt.WindowType.Widget)
        self._surface = surface
        self.start_track(self.floor, SidebarLayout.maximum_percent, SidebarLayout.minimum_percent)
        self.setToolTip(self.track_tooltip)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def _cell(self) -> int:
        return max(1, self.fontMetrics().horizontalAdvance("─"))

    def _cells(self) -> int:
        return max(1, self.contentsRect().width() // self._cell())

    def set_range(self, minimum: int, maximum: int, value: int) -> None:
        super().set_range(minimum, maximum, value)
        self.draw()

    def draw(self) -> None:
        """The widest track whose text fits the label: the percentage's digits are wider
        than the track's cells in a proportional font, so the fit is measured, not assumed."""
        width = self.contentsRect().width()
        cells = self._cells()
        text = self.track_text(cells)
        while cells > 1 and self.fontMetrics().horizontalAdvance(text) > width:
            cells -= 1
            text = self.track_text(cells)
        self.setText(text)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self.draw()

    def _pick(self, event) -> None:
        value = self.value_at(int(event.position().x()) // self._cell(), self._cells(), self.reversed)
        if value != self.value:
            self.track_moved(self._surface, value)
            self.draw()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.begin_track(self._surface)
            self._pick(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if event.buttons() & Qt.MouseButton.LeftButton:
            event.accept()
            self._pick(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            self.track_released(self._surface)


class QtGripPointer(GestureControl):
    """A Qt grip's press, drag and release, for the resize handle and the toggle strip alike,
    through the shared gesture states: a press that travels more than a few pixels is a drag
    through the shared grip, a release before that is the grip's click."""

    drag_threshold = 4

    def __init__(self, surface: QtSideBar) -> None:
        super().__init__(surface)
        self.setWindowFlags(Qt.WindowType.Widget)
        self._surface = surface
        self._gesture: Gesture = NO_GESTURE

    @property
    def grip_surface(self) -> QtSideBar:
        return self._surface

    def grip_viewport_extent(self) -> int:
        chrome = self._surface.parentWidget()
        return self._surface.placement.side.extent(Size(chrome.width(), chrome.height()))

    @staticmethod
    def _position(event) -> Offset:
        point = event.globalPosition().toPoint()
        return Offset(point.x(), point.y())

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            origin = self._position(event)
            self._gesture = PressedGesture(origin)
            self.begin_grip(origin)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        self._gesture.mouseMoveEvent(event, self)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._gesture.handle_qt_release(event, self)


class QtSideBarToggle(QtGripPointer, SidebarToggleFace, QtSingleHintTarget, QLabel, metaclass=PyQtWidgetMeta):
    """The toggle strip on the conversation-facing side, as Textual's `SideBarToggle`: the
    edge's arrows around the heading. A click shows or hides the pane; a drag resizes it
    exactly as the resize handle does. A column strip draws its heading turned to read along
    the strip, where a terminal can only stack the letters one per row."""

    def activate_hint_target(self) -> object:
        return self.grip_clicked()

    def __init__(self, surface: QtSideBar) -> None:
        super().__init__(surface)
        self.setObjectName("SidebarToggle")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, toad_platform.host.input_modality.hover_highlights)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._symbol = self._heading = ""
        self._leading_splitter = False
        self._trailing_splitter = False
        self._fg_colour: QColor | None = None
        self._hover_fg_colour: QColor | None = None
        self._toggle_text = ""
        self._toggle_tooltip = ""
        self._hover_highlights = toad_platform.host.input_modality.hover_highlights
        self._turned_layout_key: tuple[str, int, str] | None = None
        self._turned_layout: tuple[str, int, int] = ("", 0, 1)
        self._hold_origin = Offset(0, 0)
        self._hold_fired = False
        self._hold_timer = QTimer(self)
        self._hold_timer.setSingleShot(True)
        self._hold_timer.timeout.connect(self._on_hold_timeout)

    def _on_hold_timeout(self) -> None:
        self._hold_fired = True
        self._gesture = NO_GESTURE
        self._surface.reveal_or_toggle_controls()

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.RightButton:
            event.accept()
            self._hold_timer.stop()
            self._gesture = NO_GESTURE
            self._surface.reveal_or_toggle_controls()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._hold_fired = False
            self._hold_origin = self._position(event)
            self._hold_timer.start(500)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._hold_timer.isActive():
            delta = self._position(event) - self._hold_origin
            if abs(delta.x) + abs(delta.y) > self.drag_threshold:
                self._hold_timer.stop()
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        self._hold_timer.stop()
        if event.button() == Qt.MouseButton.LeftButton and self._hold_fired:
            self._hold_fired = False
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # type: ignore[override]
        event.accept()

    def paint_theme(self, renderer: QtLineRenderer, *, scale: int = 100) -> None:
        """Apply the resting and hover colour roles inherited from `SidebarToggleFace`."""
        pad_x = scaled_px(2, scale)
        bg = renderer.theme(self.background_tone)
        fg = renderer.theme(self.foreground_colour)
        hover_bg = renderer.theme(self.hover_background_colour)
        hover_fg = renderer.theme(self.hover_foreground_colour)
        self._fg_colour = QColor(fg)
        self._hover_fg_colour = QColor(hover_fg)
        modality = toad_platform.host.input_modality
        self._hover_highlights = modality.hover_highlights
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, modality.hover_highlights)
        QtLineRenderer.apply_sheet(
            self,
            f"QLabel#SidebarToggle {{"
            f" background-color: {bg}; color: {fg}; border: none; padding: 0px {pad_x}px; }}"
            + modality.hover_rule(
                f"QLabel#SidebarToggle:hover {{ background-color: {hover_bg}; color: {hover_fg}; }}"
            ),
        )
        self.update()

    def enterEvent(self, event) -> None:  # type: ignore[override]
        super().enterEvent(event)
        self.update()

    def leaveEvent(self, event) -> None:  # type: ignore[override]
        super().leaveEvent(event)
        self.update()

    def set_band_splitters(self, leading: bool, trailing: bool) -> None:
        if self._leading_splitter != leading or self._trailing_splitter != trailing:
            self._leading_splitter = leading
            self._trailing_splitter = trailing
            self.update()

    def show_toggle(self, text: str, tooltip: str) -> None:
        if text != self._toggle_text:
            self._toggle_text = text
            self.setText(text)
        tip = f"{tooltip} · drag to resize · hold or right-click for bar settings"
        if tip != self._toggle_tooltip:
            self._toggle_tooltip = tip
            self.setToolTip(tip)

    def show_turned(self, symbol: str, heading: str) -> None:
        """What a column strip draws: the edge's arrow upright at each end, the heading turned
        to read along the strip between them."""
        if symbol == self._symbol and heading == self._heading:
            return
        self._symbol, self._heading = symbol, heading
        self._turned_layout_key = None
        self.update()

    def _draw_hairlines(self, painter: QPainter, *, vertical: bool) -> None:
        painter.save()
        painter.setPen(self.palette().color(QPalette.ColorRole.Mid))
        w, h = self.width(), self.height()
        x1, y1, x2, y2 = self._surface.placement.side.inner_hairline(w, h)
        painter.drawLine(x1, y1, x2, y2)
        if vertical and self._leading_splitter:
            painter.drawLine(0, 0, 0, h)
        if self._trailing_splitter:
            painter.drawLine(w - 1, 0, w - 1, h)
        painter.restore()

    def paintEvent(self, event) -> None:  # type: ignore[override]
        w, h = self.width(), self.height()
        if h <= w:
            super().paintEvent(event)
            painter = QPainter(self)
            self._draw_hairlines(painter, vertical=False)
            return
        painter = QPainter(self)
        option = QStyleOption()
        option.initFrom(self)
        self.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget, option, painter, self)
        hovered = self._hover_highlights and (
            self.underMouse() or bool(option.state & QStyle.StateFlag.State_MouseOver)
        )
        pen_colour = (
            (self._hover_fg_colour if hovered else self._fg_colour)
            or option.palette.color(QPalette.ColorRole.WindowText)
        )
        painter.setPen(pen_colour)
        layout_key = (self._heading, h, self.font().key())
        if layout_key != self._turned_layout_key:
            metrics = self.fontMetrics()
            line = metrics.lineSpacing()
            shown = metrics.elidedText(self._heading, Qt.TextElideMode.ElideRight, max(0, h - 4 * line))
            reach = metrics.horizontalAdvance(shown) // 2 + line
            self._turned_layout_key = layout_key
            self._turned_layout = (shown, reach, line)
        shown, reach, line = self._turned_layout
        middle = h // 2
        painter.drawText(QRect(0, middle - reach - line, w, line), Qt.AlignmentFlag.AlignCenter, self._symbol)
        painter.drawText(QRect(0, middle + reach, w, line), Qt.AlignmentFlag.AlignCenter, self._symbol)
        painter.save()
        painter.translate(w / 2, middle)
        painter.rotate(90 if self._surface.placement.side.sign < 0 else -90)
        painter.drawText(QRect(-reach, -w // 2, 2 * reach, w), Qt.AlignmentFlag.AlignCenter, shown)
        painter.restore()
        self._draw_hairlines(painter, vertical=True)


class QtSidebarResizeHandle(QtGripPointer, SidebarResizeGrip, QWidget, metaclass=PyQtWidgetMeta):
    """The line between the content and the toggle strip, as Textual's
    `SidebarResizeHandle`: a drag resizes through the shared `SidebarResizeGrip` (released at
    the wall it folds the pane); a press without a drag shows or hides the slider and
    placement controls."""

    def __init__(self, surface: QtSideBar) -> None:
        super().__init__(surface)
        self.setToolTip(self.grip_tooltip)

    def paintEvent(self, event) -> None:  # type: ignore[override]
        """The handle's line, as the edge's ``handle_text`` draws it in a terminal: one
        unbroken stroke down a column handle or across a row handle."""
        painter = QPainter(self)
        painter.setPen(self.palette().color(QPalette.ColorRole.Mid))
        middle = self.rect().center()
        if self.height() >= self.width():
            painter.drawLine(middle.x(), 0, middle.x(), self.height())
        else:
            painter.drawLine(0, middle.y(), self.width(), middle.y())


class QtSideBar(StoredSidebarLayout, SidebarSurface, QWidget, metaclass=PyQtWidgetMeta):
    """One sidebar role's surface: its content over the extent slider and placement actions,
    the resize handle and the toggle strip, each where ``SidebarSurface.surface_parts`` puts
    it for the placement's edge. Folded, only the strip shows."""

    def __init__(self, layout: SidebarLayout, identity: type[SidebarPlacement], content: QWidget, *,
                 heading: Callable[[], str], laid_out: Callable[[], None],
                 client: ClientApplication, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("SidebarPane")
        # Native background fill lets Qt skip the conversation behind an opaque drawer.
        self.setAutoFillBackground(True)
        self._layout = layout
        self._identity = identity
        self._heading = heading
        self._laid_out = laid_out
        self._client = client
        self.content = content
        self.content_stack = QWidget(self)
        self.content_stack.setObjectName("sidebar-content-stack")
        self.content_stack.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.controls = QWidget(self.content_stack)
        self.controls.setObjectName("SidebarBarControls")
        self.controls.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.slider = QtSidebarSlider(self)
        self.slider.setParent(self.controls)
        self._actions = [QtSidebarAction(action, self) for action in self.placement_actions()]
        self._grid = QGridLayout()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(0)
        controls = QVBoxLayout(self.controls)
        controls.setContentsMargins(0, 0, 0, 0)
        controls.setSpacing(0)
        controls.addWidget(self.slider)
        controls.addLayout(self._grid)
        stack = QVBoxLayout(self.content_stack)
        stack.setContentsMargins(0, 0, 0, 0)
        stack.setSpacing(0)
        content.setParent(self.content_stack)
        stack.addWidget(content, 1)
        stack.addWidget(self.controls)
        self.handle = QtSidebarResizeHandle(self)
        self.toggle = QtSideBarToggle(self)
        self._cells = Size(1, 1)
        self._shown_actions: tuple[QtSidebarAction, ...] = ()

    def paint_theme(
        self, renderer: QtLineRenderer, *, scrollbar_qss: str = "", scale: int = 100
    ) -> None:
        """Apply `SidebarSurface` colour roles directly to this pane without clobbering
        child widgets (`QtSideBarToggle`, `QtSidebarSearch`, `QtSidebarPanelFrame`) that
        inherit their own theme roles."""
        surface = renderer.theme(self.tone)
        ink = renderer.theme(self.foreground_colour)
        controls_bg = renderer.theme(SidebarHeaderToneColour)
        controls_border = renderer.theme(SidebarSearchBorderToneColour)
        palette = self.palette()
        palette.setColor(self.backgroundRole(), QColor(surface))
        palette.setColor(self.foregroundRole(), QColor(ink))
        self.setPalette(palette)
        self.setStyleSheet(
            f"QWidget#sidebar-content-stack {{"
            f" background-color: {surface}; color: {ink}; }}"
            f"QWidget#SidebarBarControls {{"
            f" background-color: {controls_bg}; color: {ink};"
            f" border-top: 1px solid {controls_border}; }}"
            + scrollbar_qss
        )
        self.toggle.paint_theme(renderer, scale=scale)

    @property
    def placement_identity(self) -> type[SidebarPlacement]:
        return self._identity

    @property
    def collapsed(self) -> bool:
        return self._layout.is_collapsed(self._identity)

    @property
    def client(self) -> ClientApplication:
        return self._client

    def lay_out(self) -> None:
        self._laid_out()

    def store_collapsed(self, value: bool) -> None:
        self._layout.set_collapsed(self._identity, value)

    def show_controls(self, shown: bool) -> None:
        self.controls.setVisible(shown)

    _presented_state: tuple | None = None

    def present(self, *, force: bool = False) -> None:
        """Draw the strip, the slider and the placement actions from the one layout."""
        folded = self.shown_collapsed
        placement = self.placement
        side = placement.side
        heading = self._heading()
        alone = self.holds_alone
        controls_wanted = self.controls_wanted and self.resizable
        state = (folded, placement, heading, alone, controls_wanted)
        if not force and state == self._presented_state:
            return
        self._presented_state = state
        self.toggle.present_toggle(folded, side, side, heading)
        self.toggle.show_turned(side.toggle_symbol(folded), heading)
        self.present_extent_track(self.slider)
        self.present_placement_controls(iter(self._actions), self._layout, self._identity)
        # Two actions to a row, as SidebarLayoutActions grids them; an action the layout
        # hides leaves no gap. Only rebuild the grid when the visible actions actually changed.
        shown = tuple(action for action in self._actions if not action.isHidden())
        if shown != self._shown_actions:
            self._shown_actions = shown
            drain_layout_items(self._grid)
            for index, action in enumerate(shown):
                self._grid.addWidget(action, index // 2, index % 2)
        self.content_stack.setVisible(not folded)
        # Holding the window alone there is nothing beside the bar to fold it for or to
        # grip: only its content shows.
        self.toggle.setVisible(not alone)
        self.handle.setVisible(False)
        self.controls.setVisible(controls_wanted and not alone)

    def place(self, rect: QRect, cells: Size, *, folded: bool | None = None) -> None:
        """Take ``rect`` (``cells`` in the chrome's grid) and lay the parts inside it."""
        if self.geometry() != rect:
            self.setGeometry(rect)
        self._cells = cells
        effective_folded = self.shown_collapsed if folded is None else folded
        local = QRect(0, 0, rect.width(), rect.height())
        parts = self.surface_parts(cells, folded=effective_folded)
        toggle_rect = cells_to_pixels(parts.toggle, cells, local)
        if self.toggle.geometry() != toggle_rect:
            self.toggle.setGeometry(toggle_rect)
        handle_rect = cells_to_pixels(parts.handle, cells, local)
        if self.handle.geometry() != handle_rect:
            self.handle.setGeometry(handle_rect)
        # Keep the hidden content stack at its last open width while folded so folding and
        # reopening never squish ConversationRows to width 0 and trigger an O(N^2) refit storm.
        if not effective_folded and parts.content.width > 0 and parts.content.height > 0:
            content_rect = self._held_content(cells_to_pixels(parts.content, cells, local))
            if self.content_stack.geometry() != content_rect:
                self.content_stack.setGeometry(content_rect)

    def _held_content(self, content: QRect) -> QRect:
        """While a grip holds an extent the content keeps its length along the drag, against
        the wall: the bar's edge moves, and its rows are fitted to the new width once, when the
        hold ends, as the conversation's are."""
        held = self.content_stack.geometry()
        if not self._layout.holding or held.isEmpty() or self.shown_collapsed:
            return content
        side = self.placement.side
        if side.coordinate(Offset(1, 0)) != 0:
            left = content.left() if side.sign > 0 else content.right() + 1 - held.width()
            return QRect(left, content.top(), held.width(), content.height())
        top = content.top() if side.sign > 0 else content.bottom() + 1 - held.height()
        return QRect(content.left(), top, content.width(), held.height())


class PaneSlide(TransitionTarget):
    """One sidebar sliding open or folded on the shared clock, as ui_theme's
    ``SIDEBAR_ENTER`` / ``SIDEBAR_EXIT`` ease it. The pane keeps its open size and only moves,
    so nothing inside it lays out again per frame: opening, it slides out from behind its strip
    over the pages, which narrow once it has arrived; folding, the pages widen at once and the
    pane slides back under its strip."""

    def __init__(self, chrome: QtWorkspaceChrome, bar: QtSideBar, opened: PlacedSidebar,
                 folded: PlacedSidebar, *, opening: bool, pages: QRect) -> None:
        self.chrome, self.bar = chrome, bar
        self.opening, self.pages = opening, pages
        self.target = opened if opening else folded
        self.opened = chrome.pixels(opened)
        travel = 2 * (chrome.pixels(folded).center() - self.opened.center())
        horizontal = bar.placement.side.coordinate(Offset(1, 0)) != 0
        self.away = QPoint(travel.x(), 0) if horizontal else QPoint(0, travel.y())
        # During a closing slide `bar.collapsed` is already True: lay out in the opened
        # arrangement (`folded=False`) BEFORE revealing `content_stack` so `showEvent` sees
        # the opened geometry on its first pass instead of laying out at the folded rect.
        bar.place(self.opened, opened.region, folded=False)
        bar.content_stack.setVisible(True)
        self.apply_amount(0.0 if opening else 1.0)
        self.start_transition(chrome.clock, SIDEBAR_ENTER if opening else SIDEBAR_EXIT)

    @property
    def animation_visible(self) -> bool:
        return self.chrome.isVisible()

    def apply_amount(self, amount: float) -> None:
        """``amount`` is how much of the pane shows: 1 open, 0 behind its strip."""
        self.bar.move(self.opened.topLeft() + self.away * (1 - amount))

    def cancel(self) -> None:
        """Abort an in-flight slide that is being replaced immediately by a reverse slide,
        skipping the throwaway intermediate `present()` + `place()` + `pages.setGeometry()`."""
        super().cancel()
        self.chrome.slides.pop(self.bar, None)

    def land(self) -> None:
        """Land where the arrangement put the bar, and let the pages take their place."""
        self.chrome.slides.pop(self.bar, None)
        if not self.opening:
            self.bar.content_stack.setVisible(False)
        self.bar.present(force=True)
        self.bar.place(self.chrome.pixels(self.target), self.target.region)
        if self.opening and self.chrome.pages.geometry() != self.pages:
            self.chrome.pages.setGeometry(self.pages)


class QtWorkspaceChrome(StoredSidebarLayout, SidebarChromeArrangement[QtSideBar], QWidget, metaclass=PyQtWidgetMeta):
    """The conversation pages and the sidebars, placed where the shared arrangement resolves
    them for this widget's size in cells: a pushing sidebar narrows the pages by its gutter, a
    floating one lies over them, a folded one is its strip. A bar that folds or opens slides
    there on the shared animation clock."""

    def __init__(self, layout: SidebarLayout, pages: QWidget, *, clock: AnimationClock,
                 available: Callable[[type[SidebarPlacement]], bool], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self._layout = layout
        self._available = available
        self.clock = clock
        self.pages = pages
        pages.setParent(self)
        self.sidebars: tuple[QtSideBar, ...] = ()
        self.placed: dict[QtSideBar, PlacedSidebar] = {}
        self.slides: dict[QtSideBar, PaneSlide] = {}
        self._keyboard_open: bool = False
        self._last_arrange_state: tuple | None = None

    def set_keyboard_open(self, keyboard_open: bool) -> None:
        """Hide collapsed bottom-docked toggle strips while a soft keyboard is up so the
        composer sits flush on top of the keyboard instead of floating over dead chrome.
        An open sidebar (for example, searching channels) stays visible."""
        if keyboard_open != self._keyboard_open:
            self._keyboard_open = keyboard_open
            self.arrange(animate=False)

    def presented_sidebars(self) -> tuple[QtSideBar, ...]:
        return tuple(
            bar for bar in self.sidebars
            if self._available(bar.placement_identity)
            and bar.placement.side.shown_with_keyboard(self._keyboard_open, bar.shown_collapsed)
        )

    def cells(self) -> Size:
        """The sidebar grid in native font units, with equally thick row and column grips.

        A column grip spans several character cells; a row grip spans one line. Give that
        line the same room instead of squeezing a folded horizontal label against its
        edges. Both open and folded panes use this grid, including during their slide.
        """
        metrics = self.fontMetrics()
        grip = max(
            metrics.averageCharWidth() * WidthSidebarEdge.collapsed_extent,
            metrics.lineSpacing() * HeightSidebarEdge.collapsed_extent,
        ) + UiGap.tight
        column = max(1, ceil(grip / WidthSidebarEdge.collapsed_extent))
        row = column * WidthSidebarEdge.collapsed_extent // HeightSidebarEdge.collapsed_extent
        return Size(max(1, self.width() // column), max(1, self.height() // row))

    def arrange(self, *, animate: bool = True) -> None:
        cells = self.cells()
        pixels = self.rect()
        arranged = self.arrange_chrome(cells)
        pages = cells_to_pixels(arranged.content, cells, pixels)
        collapsed = {bar.placement_identity: bar.shown_collapsed for bar in self.sidebars if bar in arranged.bars}
        hold_pages = False
        order = {identity: index for index, identity in enumerate(self._layout.ordered())}
        ordered_bars = tuple(sorted(self.sidebars, key=lambda bar: order[bar.placement_identity]))
        arrange_state = (
            cells,
            pixels,
            pages,
            tuple((bar.placement_identity, arranged.bars.get(bar), bar.shown_collapsed) for bar in ordered_bars),
            bool(self.slides),
        )
        if arrange_state == self._last_arrange_state and not self.slides and self.pages.geometry() == pages:
            return
        self._last_arrange_state = arrange_state
        for bar in ordered_bars:
            region = arranged.bars.get(bar)
            if region is None:
                self._land(bar)
                self.placed.pop(bar, None)
                bar.toggle.set_band_splitters(False, False)
                bar.hide()
                continue
            leading = self._layout.splits_before(bar.placement_identity, collapsed)
            trailing = (
                self._layout.splits_after(bar.placement_identity, collapsed)
                and (bar.shown_collapsed or not self._layout.next_in_band_folded(bar.placement_identity, collapsed))
            )
            bar.toggle.set_band_splitters(leading, trailing)
            now = PlacedSidebar(region, bar.shown_collapsed)
            slide = self.slides.get(bar)
            if slide is not None and slide.target == now:
                slide.pages = pages
                hold_pages = hold_pages or slide.opening
                bar.raise_()
                continue
            before = self.placed.get(bar)
            will_slide = (
                animate and before is not None and before.folded != now.folded
                and self.clock.enabled and self.isVisible()
            )
            if will_slide and slide is not None:
                slide.cancel()
            else:
                self._land(bar)
            self.placed[bar] = now
            if will_slide:
                opening = not now.folded
                self.slides[bar] = PaneSlide(self, bar, now if opening else before,
                                             before if opening else now,
                                             opening=opening, pages=pages)
                hold_pages = hold_pages or opening
            else:
                bar.place(cells_to_pixels(region, cells, pixels), region)
            bar.show()
            bar.raise_()
        if not hold_pages and self.pages.geometry() != pages:
            self.pages.setGeometry(pages)

    def pixels(self, placed: PlacedSidebar) -> QRect:
        """A placed sidebar's cells as this chrome's pixels."""
        return cells_to_pixels(placed.region, self.cells(), self.rect())

    def _land(self, bar: QtSideBar) -> None:
        slide = self.slides.get(bar)
        if slide is not None:
            slide.finish()

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self.arrange(animate=False)
