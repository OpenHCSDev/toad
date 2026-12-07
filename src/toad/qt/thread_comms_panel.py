"""Qt rendering of the thread-comms sidebar panel: a head naming the bus, the thread and what
runs it (`QtCoordinationStatus`, as Textual's `CoordinationStatus`), then relationship rows
grouped by their `RelationshipGroup` family, plus a header control for `ThreadSort`.

Reads the same `ThreadCommsSnapshot` that Textual's `ThreadCommsSidebar` reads (via
`toad.client.thread_comms_source.RelationshipReads.relationships`), and writes the sort
order through the same `RelationshipReads.set_relationship_order`. Per-session UI state
(group-expansion, selected row) survives tab switches via the toolkit-neutral
`toad.client.relationship_tree_state.RelationshipTreeState` — one state owner, two
renderers.
"""
from __future__ import annotations

import asyncio
from abc import ABC
from collections.abc import Awaitable
from dataclasses import dataclass
from functools import partial

from agent_comms.display_order import ThreadSort
from agent_comms.ui_model.message_category import MessageCategory
from agent_comms.registry.relationships import (
    RelationshipEntry,
    RelationshipGroup,
    ThreadCommsSnapshot,
)
from PySide6.QtCore import Qt
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QSizePolicy,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)
from ui_theme.scheme import ForegroundColour, MutedColour

from toad.client.coordination_panel import CoordinationStateReport, CoordinationStatusView
from toad.client.menu_entry import MenuEntry
from toad.client.theme_tones import TreeDisclosureHoverToneColour, TreeDisclosureToneColour
from toad.qt.session_panel import SessionPanel
from toad.qt.tap_flash import QtTextButton
from toad.thread_sidebar_declarations import CommsSidebarPanel
from toad.client.category_selection import CategorySelection
from toad.client.relationship_tree_state import RelationshipPanel, RelationshipTreeState
from toad.client.sidebar_filter import SidebarFilter
from toad.client.sort_control import RelationshipOrder
from toad.qt.channel_sort import QtSortButton
from toad.client.sort_control import ThreadSortForm
from toad.thread_identity import NoThreadIdentity, SessionIdentity
from toad.qt.metrics import UiGap
from toad.qt.sidebar_tree import QtDisclosureTree, _scrollbar_qss
from toad.client.relationship_row_menu import entry_target
from toad.client.sidebar_lines import LineMenuTree, RelationshipLine

# The relationship an entry row shows; a group's own line keeps its group in UserRole.
_ENTRY = Qt.ItemDataRole.UserRole.value + 1


class QtRelationshipSort(RelationshipOrder, QtSortButton[ThreadSort]):
    """The comms panel header's relationship order, as Textual's `RelationshipSort`: the
    shared `RelationshipOrder` labels it from the snapshot's groups and writes each group."""

    def __init__(self, panel: QtThreadCommsPanel) -> None:
        self._panel = panel
        super().__init__(ThreadSortForm, "relationships", panel)

    async def write_picked(self, order: type[ThreadSort]) -> None:
        await self._panel.write_order(order)


class QtCoordinationStatus(CoordinationStatusView, QWidget, metaclass=PyQtWidgetMeta):
    """The Comms panel's head, as Textual's `CoordinationStatus`: which bus, which thread and
    what runs it, with the report's tooltip. Its panel follows each bound view's identity."""

    def __init__(self, app, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.app = app
        self._read: asyncio.Future[None] | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._label = QLabel("", self)
        self._label.setWordWrap(True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self._label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        layout.addWidget(self._label)
        self.identity_changed(NoThreadIdentity())

    def start_read(self, read: Awaitable[None]) -> None:
        if self._read is not None:
            self._read.cancel()
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            read.close()
            return
        self._read = asyncio.ensure_future(read)

    def show_report(self, report: CoordinationStateReport) -> None:
        self._label.setText(report.summary_text())
        self.setToolTip(report.tooltip_text())


class QtRelationshipItem(RelationshipLine, QTreeWidgetItem):
    """One relationship in the Comms panel, as Textual's `RelationshipRow`: its menu is the
    shared `RelationshipLine.menu_entries` (Open while available, Copy name)."""

    def __init__(self, panel: QtThreadCommsPanel, parent: QTreeWidgetItem, group, entry: RelationshipEntry) -> None:
        super().__init__(parent, [entry.target if entry.available else f"{entry.target} (unavailable)"])
        self.panel, self.group, self.entry = panel, group, entry
        self.target, self.available = entry_target(entry), entry.available

    @property
    def menu_tree(self) -> QtThreadCommsPanel:
        return self.panel


class RelationshipRowItem(ABC):
    """Tree row item queried for its relationship entry."""

    def _row_entry(self) -> tuple[object, RelationshipEntry] | None:
        pass

    @classmethod
    def from_optional(cls, value: QTreeWidgetItem | None) -> RelationshipRowItem:
        return AbsentRelationshipRowItem() if value is None else HeldRelationshipRowItem(value)


@dataclass(frozen=True)
class AbsentRelationshipRowItem(RelationshipRowItem):
    """Absent `RelationshipRowItem` carrying no value."""


@dataclass(frozen=True)
class HeldRelationshipRowItem(RelationshipRowItem):
    """Held `RelationshipRowItem` carrying its present value."""

    value: QTreeWidgetItem

    def _row_entry(self) -> tuple[object, RelationshipEntry] | None:
        if self.value.data(0, _ENTRY) is None:
            return None
        return (self.value.parent().data(0, Qt.ItemDataRole.UserRole), self.value.data(0, _ENTRY))


class QtThreadCommsPanel(LineMenuTree, RelationshipPanel, SessionPanel, QScrollArea, metaclass=PyQtWidgetMeta):
    panel_type = CommsSidebarPanel

    """Renders a thread's relationship rows inside one scrolling panel (matching Textual's
    `ThreadCommsSidebar(VerticalScroll)`): head (`QtCoordinationStatus`), context line,
    message-category toggles, and a content-fitted `QtDisclosureTree` of `RelationshipGroup`
    sections. One outer `QScrollArea` scrolls everything together so narrow or bottom-docked
    panes never crush the tree into a sliver."""

    def __init__(self, app, search: SidebarFilter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("toad-thread-comms-panel")
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._app = app
        # The thread sidebar's search narrows the relationship rows, as Textual's
        # `ThreadCommsSidebar` follows its sidebar's search (`SearchFollower`).
        self._search = search
        search.subscribe(lambda _text: self._reapply_search())
        self._states: dict[SessionIdentity, RelationshipTreeState] = {}
        self._snapshot: ThreadCommsSnapshot | None = None
        self._snapshot_identity: SessionIdentity | None = None
        self._revision: object = None
        self._refresh_task: asyncio.Task | None = None
        self._check_columns = 0

        self._body = QWidget(self)
        self._body.setObjectName("toad-thread-comms-body")
        column = QVBoxLayout(self._body)
        column.setContentsMargins(UiGap.frame, UiGap.normal, UiGap.frame, UiGap.normal)
        column.setSpacing(UiGap.normal)
        self.head = QtCoordinationStatus(app, self._body)
        column.addWidget(self.head)
        context_row = QHBoxLayout()
        context_row.setContentsMargins(0, 0, 0, 0)
        context_row.setSpacing(UiGap.normal)
        self._context = QLabel("", self._body)
        self._context.setObjectName("toad-thread-comms-context")
        self._context.setWordWrap(True)
        self._context.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        context_row.addWidget(self._context, 1)
        self._shadow_button = QtTextButton(self._body)
        self._shadow_button.setObjectName("toad-thread-shadow-toggle")
        self._shadow_button.setText(self.shadow_button_label(None))
        self._shadow_button.setToolTip(
            "Toggle event-driven backseat shadow watches for this thread"
        )
        self._shadow_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._shadow_button.clicked.connect(self._open_shadow_picker)
        context_row.addWidget(self._shadow_button, 0)
        column.addLayout(context_row)
        # The relationship order sits on the panel's page header, as Textual's
        # `CommsSessionPanel.make_header` puts `RelationshipSort` there.
        self.sort = QtRelationshipSort(self)
        # One toggle per message category under the context line, as Textual's
        # `ThreadCommsSidebar` composes its `MessageFilter`s: each writes the bound view's
        # `CategorySelection`, and a view that filters nothing hides them.
        self._checks_holder = QWidget(self._body)
        self._checks_holder.setObjectName("toad-thread-comms-checks")
        self._checks_grid = QGridLayout(self._checks_holder)
        self._checks_grid.setContentsMargins(0, 0, 0, 0)
        self._checks_grid.setHorizontalSpacing(UiGap.frame)
        self._checks_grid.setVerticalSpacing(UiGap.tight)
        self._checks: dict[type[MessageCategory], QCheckBox] = {}
        for category in MessageCategory.members_with(MessageCategory):
            check = QCheckBox(category.label, self._checks_holder)
            check.toggled.connect(partial(self._category_toggled, category))
            self._checks[category] = check
        self._relayout_checks()
        column.addWidget(self._checks_holder)
        self._tree = QtDisclosureTree(self._body)
        self._tree.setObjectName("toad-thread-comms-tree")
        self._tree.setFrameShape(QFrame.Shape.NoFrame)
        self._tree.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._tree.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self._tree.setSelectionMode(QtDisclosureTree.SelectionMode.NoSelection)
        self._tree.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._tree.itemExpanded.connect(self._item_expanded)
        self._tree.itemCollapsed.connect(self._item_collapsed)
        # A row opens on a tap and offers Open / Copy on a right-click or a held finger,
        # as Textual's `RelationshipRow` does (`request_navigation`, `show_row_menu`).
        self._tree.itemClicked.connect(self._item_clicked)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._offer_row_menu)
        column.addWidget(self._tree)
        column.addStretch(1)
        self.setWidget(self._body)
        app.renderer.themed(self, self.paint_colours)

    def paint_colours(self) -> None:
        renderer = self._app.renderer
        ink = renderer.theme(ForegroundColour)
        muted = renderer.theme(MutedColour)
        btn_bg = renderer.theme(TreeDisclosureToneColour)
        btn_hover = renderer.theme(TreeDisclosureHoverToneColour)
        self._tree.sync_disclosure_colours(renderer)
        self.setStyleSheet(
            "QScrollArea#toad-thread-comms-panel, QWidget#toad-thread-comms-body,"
            " QWidget#toad-thread-comms-checks { background: transparent; border: none; }"
            f"QLabel#toad-thread-comms-context {{ color: {muted}; }}"
            f"QToolButton#toad-thread-shadow-toggle {{"
            f" background-color: {btn_bg}; color: {ink}; border: none; border-radius: 3px;"
            f" padding: 2px 8px; }}"
            f"QToolButton#toad-thread-shadow-toggle:hover {{ background-color: {btn_hover}; }}"
            f"QTreeWidget#toad-thread-comms-tree {{"
            f" background: transparent; color: {ink}; border: none; }}"
            + _scrollbar_qss(renderer)
        )
        self._relayout_checks(force=True)
        self._sync_tree_height()

    def _relayout_checks(self, *, force: bool = False) -> None:
        checks = tuple(self._checks.values())
        if not checks:
            return
        max_w = max(check.sizeHint().width() for check in checks)
        avail = max(0, self.viewport().width() - 2 * UiGap.frame)
        columns = 2 if avail >= 2 * max_w + UiGap.frame else 1
        if not force and columns == self._check_columns:
            return
        self._check_columns = columns
        while self._checks_grid.count():
            self._checks_grid.takeAt(0)
        for index, check in enumerate(checks):
            self._checks_grid.addWidget(check, index // columns, index % columns)
        for col in range(2):
            self._checks_grid.setColumnStretch(col, 1 if col < columns else 0)

    def _sync_tree_height(self) -> None:
        total = 0
        fallback = max(self._tree.fontMetrics().height() + 8, 24)

        def walk(parent: QTreeWidgetItem) -> None:
            nonlocal total
            for index in range(parent.childCount()):
                item = parent.child(index)
                if item.isHidden():
                    continue
                model_index = self._tree.indexFromItem(item)
                row_h = self._tree.rowHeight(model_index)
                if row_h <= 0:
                    row_h = self._tree.sizeHintForIndex(model_index).height()
                total += max(row_h, fallback)
                if item.isExpanded():
                    walk(item)

        walk(self._tree.invisibleRootItem())
        self._tree.setFixedHeight(total + 4 if total > 0 else 0)

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._relayout_checks()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._relayout_checks()
        self._sync_tree_height()

    def bind(self, view) -> None:
        """Follow ``view``: the head reads its thread again, then the rows repaint."""
        self.head.identity_changed(view.thread_identity)
        super().bind(view)

    @property
    def _categories(self) -> CategorySelection:
        return self._view.category_selection

    def _sync_checks(self) -> None:
        selection = self._categories
        self._checks_holder.setVisible(selection.filters)
        for category, check in self._checks.items():
            check.setVisible(selection.filters)
            check.blockSignals(True)
            check.setChecked(category in selection.visible_categories)
            check.blockSignals(False)

    def _category_toggled(self, category: type[MessageCategory], on: bool) -> None:
        self._categories.set_category(category, on)
        self._sync_checks()

    def _reapply_search(self) -> None:
        if self._snapshot is not None and self._snapshot_identity == self.thread_identity:
            self._apply(self._snapshot)
        else:
            self.present()

    def present(self, *, force: bool = False) -> None:
        if force:
            self._revision = None
        self._sync_checks()
        asyncio.ensure_future(self._refresh())

    async def _refresh(self) -> None:
        if self._refresh_task is not None and not self._refresh_task.done():
            return
        self._refresh_task = asyncio.current_task()
        try:
            await self.thread_identity.inspect_owner(
                self._refresh_owner,
                self.show_source_unavailable,
            )
        finally:
            self._refresh_task = None

    async def _refresh_owner(self, identity) -> None:
        app = self._app
        service = await self.observed_source(app.coordination_access, app.preparation, identity.root_path)
        if service is None or identity != self.thread_identity:
            return
        revision = await app.preparation.run_thread(service.wire_revision)
        if identity == self._snapshot_identity and revision == self._revision:
            return
        snapshot = await app.preparation.run_thread(service.relationships, identity.thread_name())
        if identity != self.thread_identity:
            return
        self._snapshot_identity = identity
        self._revision = revision
        self._apply(snapshot)

    def show_source_unavailable(self, text: str) -> None:
        self._snapshot = None
        self._snapshot_identity = None
        self._revision = None
        self._context.setText(text)
        self._shadow_button.setText(self.shadow_button_label(None))
        self._shadow_button.setEnabled(False)
        self._tree.clear()
        self._sync_tree_height()

    def _apply(self, snapshot: ThreadCommsSnapshot) -> None:
        self._snapshot = snapshot
        self._context.setText(self.context_line(snapshot))
        self._context.setToolTip(self.context_tooltip(snapshot))
        self._shadow_button.setText(self.shadow_button_label(snapshot))
        self._shadow_button.setEnabled(True)
        self.sort.update_groups(snapshot.sortable_groups)
        self._tree.clear()
        state = self.view_state
        for group in snapshot.groups:
            group_type = type(group)
            top = QTreeWidgetItem(self._tree, [group_type.title])
            top.setData(0, Qt.ItemDataRole.UserRole, group_type)
            expanded = state.expanded.get(group_type, True)
            top.setExpanded(expanded)
            entries = tuple(group.entries.values())
            if not entries:
                empty = QTreeWidgetItem(top, [group_type.empty_text])
                empty.setFlags(empty.flags() & ~Qt.ItemFlag.ItemIsSelectable)
            for entry in self._search.matching(entries, lambda entry: entry.target):
                self._add_entry_item(top, entry)
        self._sync_tree_height()

    def _add_entry_item(self, parent_item: QTreeWidgetItem, entry: RelationshipEntry) -> None:
        row = QtRelationshipItem(self, parent_item, parent_item.data(0, Qt.ItemDataRole.UserRole), entry)
        if entry.detail:
            row.setToolTip(0, entry.detail)
        row.setData(0, _ENTRY, entry)

    def _row_entry(self, item: RelationshipRowItem) -> tuple[object, RelationshipEntry] | None:
        """The group and relationship an entry row shows; a group or "none" line shows none."""
        return item._row_entry()

    def _item_clicked(self, item: QTreeWidgetItem) -> None:
        group_type = item.data(0, Qt.ItemDataRole.UserRole)
        if RelationshipGroup.is_group_type(group_type):
            item.setExpanded(not item.isExpanded())
            return
        shown = self._row_entry(HeldRelationshipRowItem(item))
        if shown is not None and shown[1].available:
            asyncio.ensure_future(
                self.open_current_relationship(
                    self._app.coordination_access, self._app.preparation, *shown
                )
            )

    def _offer_row_menu(self, point) -> None:
        """The relationship's own menu (`RelationshipLine.menu_entries`) for the row under
        ``point`` (viewport coordinates), in the window's menu panel; a group line has none."""
        item = self._tree.itemAt(point)
        if self._row_entry(RelationshipRowItem.from_optional(item)) is None:
            return
        asyncio.ensure_future(self._offer_read(item))

    async def _offer_read(self, item: QtRelationshipItem) -> None:
        entries = await item.menu_entries()
        self._app.offer_entries(entries)

    def relationship_opener(self, line: QtRelationshipItem):
        """Open reads the list again first (`open_current_relationship`), as Textual does."""
        return lambda: asyncio.ensure_future(
            self.open_current_relationship(
                self._app.coordination_access, self._app.preparation, line.group, line.entry
            )
        )

    def copy_name(self, name: str) -> None:
        self._app.copy_to_clipboard(name)

    def _run_shadow_toggle(self, target: str, enabled: bool) -> None:
        asyncio.ensure_future(
            self.toggle_shadow(self._app.coordination_access, self._app.preparation, target, enabled)
        )

    def _open_shadow_picker(self) -> None:
        asyncio.ensure_future(self._offer_shadow_picker())

    async def _offer_shadow_picker(self) -> None:
        entries = await self.read_shadow_picker(
            self._app.coordination_access,
            self._app.preparation,
            self._run_shadow_toggle,
        )
        if not entries:
            self.notify_comms_warning("No other agent threads available to shadow.")
            return
        self._app.offer_entries(entries)

    def relationship_extra_entries(self, line: QtRelationshipItem) -> tuple[MenuEntry, ...]:
        spec = self.shadow_toggle_spec(self._snapshot, line.entry)
        if spec is None:
            return ()
        label, enabled = spec
        target = line.entry.target
        return (MenuEntry(label=label, run=lambda t=target, on=enabled: self._run_shadow_toggle(t, on)),)

    def notify_comms_warning(self, message: str) -> None:
        self._app.show_warning(message, "Comms")

    def refresh_after_changed_entry(self) -> None:
        self.present(force=True)

    def select_relationship_target(self, target) -> None:
        self._app.open_target(target)

    def _item_expanded(self, item: QTreeWidgetItem) -> None:
        group_type = item.data(0, Qt.ItemDataRole.UserRole)
        if RelationshipGroup.is_group_type(group_type):
            self.view_state.expanded[group_type] = True
        self._sync_tree_height()

    def _item_collapsed(self, item: QTreeWidgetItem) -> None:
        group_type = item.data(0, Qt.ItemDataRole.UserRole)
        if RelationshipGroup.is_group_type(group_type):
            self.view_state.expanded[group_type] = False
        self._sync_tree_height()

    async def write_order(self, order: type[ThreadSort]) -> None:
        """`QtRelationshipSort`'s pick: every sortable group of the snapshot shown takes the
        order, through the shared `RelationshipOrder` write, as Textual's sort writes it."""
        snapshot = self._snapshot
        if snapshot is None:
            raise ValueError("Relationship ordering is not available yet")
        identity = self.thread_identity
        app = self._app
        access = app.coordination_access
        service = await app.preparation.run_thread(lambda: access.observing(identity.root_path))
        try:
            await self.sort.write_relationship_order(
                app.preparation, service, identity, snapshot.sortable_groups, order)
        finally:
            if identity == self.thread_identity:
                self.present(force=True)
