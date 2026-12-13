"""Qt rendering of the thread-comms sidebar panel: a head naming the bus, the thread and what
runs it (`QtCoordinationStatus`, as Textual's `CoordinationStatus`), message-category filters,
and relationship rows rendered by the shared `ConversationRows` / `ThreadLine` / `ChannelEntry`
/ `SidebarSection` tree family rather than a parallel hand-rolled `QTreeWidget`.

Reads the same `CommsRelationshipSnapshot` that Textual's `ThreadCommsSidebar` reads (via
`toad.client.thread_comms_source.RelationshipReads.relationships`), and writes the sort
order through the same `RelationshipReads.set_relationship_order`. Per-session UI state
(group-expansion, selected row) survives tab switches via the toolkit-neutral
`toad.client.relationship_tree_state.RelationshipTreeState` — one state owner, two
renderers.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from agent_comms.registry.relationship_store import (
    NamedEntry,
    PersonEntry,
    UnavailableEntry,
)
from agent_comms.registry.thread_views import ThreadView

import asyncio
from collections.abc import Awaitable
from functools import partial

from agent_comms.messaging.display_order import ThreadSort
from agent_comms.registry.relationships import (
    RelationshipEntry,
    RelationshipGroup,
    CommsRelationshipSnapshot,
)
from agent_comms.ui_model.message_category import MessageCategory
from agent_comms.ui_model.sidebar import ThreadRowModel
from agent_comms.ui_model.unread import UnobservedUnread
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QBoxLayout,
    QCheckBox,
    QGridLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta
from toad.qt.disclosure_tree import _scrollbar_qss
from toad.qt.scrolled_page import QtScrolledPage
from toad.qt.sidebar_panels import RowFittedTree
from ui_theme.scheme import ForegroundColour, MutedColour

from toad.client.application import ClientApplication
from toad.client.category_selection import CategorySelection
from toad.client.coordination_panel import CoordinationStateReport, CoordinationStatusView
from toad.client.menu_entry import MenuEntry
from toad.client.relationship_row_menu import entry_target
from toad.client.relationship_tree_state import (
    RelationshipEntryModelPresenter,
    RelationshipPanel,
)
from toad.client.sidebar_filter import SidebarFilter
from toad.client.sidebar_lines import OpensCollapsed, RelationshipLine
from toad.client.sort_control import RelationshipOrder, ThreadSortForm
from toad.client.theme_tones import TreeDisclosureHoverToneColour, TreeDisclosureToneColour
from toad.sidebar_rows import RowAge
from toad.qt.channel_sort import QtSortButton
from toad.qt.metrics import UiGap
from toad.qt.session_panel import RefreshingSessionPanel
from toad.no_worker import UnitFuture
from toad.qt.sidebar_tree import (
    ChannelEntry,
    ConversationRow,
    HeldRowMenu,
    KeptLines,
    OpensExpandedItem,
    SidebarItem,
    SidebarSection,
    ThreadLine,
)
from toad.qt.tap_flash import QtTextButton
from toad.thread_identity import NoThreadIdentity
from toad.qt.placement import DeferredSidebarPanel
from toad.thread_sidebar_declarations import CommsSidebarPanel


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
        self._read: UnitFuture | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._label = QLabel("", self)
        self._label.setWordWrap(True)
        self._label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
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


class QtRelationshipGroupItem(SidebarSection, OpensExpandedItem):
    """One `RelationshipGroup` section (Inbound, Outbound, Parent, Children, Collaborating,
    Shadowing, Shadowed by), persisting its open state in the shared `RelationshipTreeState`."""

    def __init__(self, panel: QtThreadCommsPanel, group_type: type[RelationshipGroup]) -> None:
        self.panel = panel
        self.group_type = group_type
        super().__init__(group_type.title)

    def opens_expanded(self) -> bool:
        return self.panel.view_state.expanded.get(self.group_type, True)

    def members_toggled(self) -> None:
        self.panel.view_state.expanded[self.group_type] = self.members_open

    def take(self, line: SidebarItem) -> None:
        super().take(line)
        self.setExpanded(self.opens_expanded())


class QtRelationshipEmptyItem(SidebarItem):
    """Quiet placeholder under an expanded relationship group that lists nobody."""

    key = "__empty__"

    def __init__(self, text: str) -> None:
        super().__init__()
        self.draw("", text, "", "")


class QtRelationshipItem(OpensCollapsed, RelationshipLine, ConversationRow):
    """One relationship row in the Comms tree, sharing `RelationshipLine.menu_entries` (Open,
    Copy name, Shadow toggle) and `ConversationRow` (alternating tones, waving name, hints,
    elided multiline detail, incremental `KeptLines` updates)."""

    def __init__(self, group: type[RelationshipGroup], entry: RelationshipEntry) -> None:
        self.group = group
        self.entry = entry
        self.available = entry.available
        super().__init__(entry_target(entry))
        self.key = entry.identity

    def activate(self, window: ClientApplication) -> None:
        del window
        if self.available:
            self.menu_tree.panel.open_relationship_row(self.group, self.entry)

    def copy_relationship_into(self, target: QtRelationshipItem) -> None:
        target.group = self.group
        target.entry = self.entry
        target.available = self.available
        target.target = self.target

    def take(self, line: SidebarItem) -> None:
        line.copy_relationship_into(self)
        super().take(line)


class QtRelationshipThreadItem(QtRelationshipItem, ThreadLine):
    """A live thread relationship row, reusing `ThreadLine` / `ThreadRowFace` for status badge,
    running name wave, unread badge, and detail line."""

    @classmethod
    def for_entry(
        cls,
        group: type[RelationshipGroup],
        entry: RelationshipEntry,
        model: ThreadRowModel,
        *,
        action_status: str = "",
        counts,
    ) -> QtRelationshipThreadItem:
        item = cls(group, entry)
        item.present_thread(model, pinned=False, action_status=action_status, counts=counts,
                            age=RowAge.of(entry.sort_timestamp))
        if entry.detail:
            badge, label, summary, _tooltip = item.drawn
            item.draw(badge, label, summary, f"{entry.target}\n{entry.detail}")
        return item


class QtRelationshipChannelItem(QtRelationshipItem, ChannelEntry):
    """A live channel relationship row, reusing `ChannelEntry` / `ChannelRowFace`."""

    @classmethod
    def for_entry(
        cls,
        group: type[RelationshipGroup],
        entry: RelationshipEntry,
        channel,
        *,
        counts,
    ) -> QtRelationshipChannelItem:
        item = cls(group, entry)
        item.present_channel(channel, counts=counts)
        if entry.detail:
            badge, label, summary, _tooltip = item.drawn
            item.draw(badge, label, summary, f"{entry.target}\n{entry.detail}")
        return item


class QtRelationshipTargetItem(QtRelationshipItem):
    """A direct non-person target (e.g. `user`) or unavailable historical relationship row."""

    def __init__(self, group: type[RelationshipGroup], entry: RelationshipEntry) -> None:
        super().__init__(group, entry)
        if not entry.available:
            self.draw("?", entry.target, "Unavailable · right-click copies name", entry.target)
        else:
            summary = entry.detail.splitlines()[0] if entry.detail else ""
            tooltip = f"{entry.target}\n{entry.detail}" if entry.detail else entry.target
            self.draw("", entry.target, summary, tooltip)


class QtRelationshipTree(RowFittedTree):
    """The Comms panel's relationship tree, built on the shared `ConversationRows` +
    `RowFittedTree` + `HeldRowMenu` + `KeptLines` family (matching the left sidebar and
    composer strips)."""

    most_rows = 10_000

    def __init__(self, panel: QtThreadCommsPanel, window: ClientApplication, parent: QWidget | None = None) -> None:
        self.panel = panel
        super().__init__(window, parent)
        self.setObjectName("toad-thread-comms-tree")
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.held_menu = HeldRowMenu(self, self)
        self.bind_row_fitting()

    def bind_row_fitting(self) -> None:
        super().bind_row_fitting()
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

    def clear_snapshot(self) -> None:
        self.retire_all()
        self.clear()
        self._last_fit_key = None
        self.fit_rows()

    def present_snapshot(self, snapshot: CommsRelationshipSnapshot, search: SidebarFilter) -> None:
        self.redraw(lambda top: self._draw_groups(snapshot, search, top))
        self._last_fit_key = None
        self.fit_rows()

    def _draw_groups(self, snapshot: CommsRelationshipSnapshot, search: SidebarFilter, top: KeptLines) -> None:
        window = self.window
        shown = window.sidebar.model_state.current_model()
        counts = window.settings.sidebar.unread_counts
        pending = window.thread_actions.pending
        for group in snapshot.groups:
            group_type = type(group)
            with top.group(QtRelationshipGroupItem(self.panel, group_type)) as section:
                entries = tuple(group.entries.values())
                if not entries:
                    section.keep(QtRelationshipEmptyItem(group_type.empty_text))
                    continue
                for entry in search.matching(entries, lambda item: item.target):
                    section.keep(self._build_entry_item(group_type, entry, shown, pending, counts))

    @staticmethod
    def _build_entry_item(
        group_type: type[RelationshipGroup],
        entry: RelationshipEntry,
        shown,
        pending,
        counts,
    ) -> QtRelationshipItem:
        return entry.present(QtEntryItem(group_type, shown, pending, counts))

    def relationship_opener(self, line: QtRelationshipItem):
        return lambda: self.panel.open_relationship_row(line.group, line.entry)

    def relationship_extra_entries(self, line: QtRelationshipItem) -> tuple[MenuEntry, ...]:
        return self.panel.relationship_extra_entries(line)



@dataclass(frozen=True)
class QtEntryItem(RelationshipEntryModelPresenter[QtRelationshipItem]):
    """The Qt tree item each kind of relationship entry becomes."""

    group: type[RelationshipGroup]
    shown: object
    pending: Mapping[str, str]
    counts: object

    def thread_rows(self) -> Mapping[str, ThreadRowModel]:
        return self.shown.threads.rows if self.shown else {}

    def person_with_model(self, entry: PersonEntry, model: ThreadRowModel) -> QtRelationshipItem:
        return QtRelationshipThreadItem.for_entry(
            self.group, entry, model, action_status=self.pending.get(entry.target, ""), counts=self.counts,
        )

    def person_without_model(self, entry: PersonEntry, person: ThreadView) -> QtRelationshipItem:
        return self.person_with_model(entry, ThreadRowModel.of(person, UnobservedUnread()))

    def named(self, entry: NamedEntry) -> QtRelationshipItem:
        channels = self.shown.channels.rows if self.shown else {}
        if entry.target in channels:
            return QtRelationshipChannelItem.for_entry(self.group, entry, channels[entry.target], counts=self.counts)
        return QtRelationshipTargetItem(self.group, entry)

    def unavailable(self, entry: UnavailableEntry) -> QtRelationshipItem:
        return QtRelationshipTargetItem(self.group, entry)

class QtThreadCommsPanel(RelationshipPanel, RefreshingSessionPanel, QtScrolledPage, metaclass=PyQtWidgetMeta):
    panel_type = CommsSidebarPanel

    """Renders a thread's relationship rows inside one scrolling panel (matching Textual's
    `ThreadCommsSidebar(VerticalScroll)`): head (`QtCoordinationStatus`), context line,
    shadow-watch picker, message-category toggles, and a shared `QtRelationshipTree`
    (`ConversationRows` + `RowFittedTree`) of `RelationshipGroup` sections."""

    def __init__(self, app, search: SidebarFilter, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("toad-thread-comms-panel")
        self._app = app
        self._search = search
        search.subscribe(lambda _text: self._reapply_search())
        self.init_relationship_panel()
        self._check_columns = 0

        self._body = self.widget()
        self._body.setObjectName("toad-thread-comms-body")
        column = self.column
        column.setContentsMargins(UiGap.frame, UiGap.normal, UiGap.frame, UiGap.normal)
        column.setSpacing(UiGap.normal)
        self.head = QtCoordinationStatus(app, self._body)
        column.addWidget(self.head)
        self._context_row = QBoxLayout(QBoxLayout.Direction.LeftToRight)
        self._context_row.setContentsMargins(0, 0, 0, 0)
        self._context_row.setSpacing(UiGap.normal)
        self._context = QLabel("", self._body)
        self._context.setObjectName("toad-thread-comms-context")
        self._context.setWordWrap(True)
        self._context.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._context.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._context_row.addWidget(self._context, 1)
        self._shadow_button = QtTextButton(self._body)
        self._shadow_button.setObjectName("toad-thread-shadow-toggle")
        self._shadow_button.setText(self.DEFAULT_SHADOW_BUTTON_LABEL)
        self._shadow_button.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._shadow_button.setToolTip(
            "Toggle event-driven backseat shadow watches for this thread"
        )
        self._shadow_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._shadow_button.clicked.connect(self._open_shadow_picker)
        self._context_row.addWidget(self._shadow_button, 0)
        column.addLayout(self._context_row)
        self.sort = QtRelationshipSort(self)
        column.addWidget(self.sort)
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
        self._tree = QtRelationshipTree(self, app, self._body)
        column.addWidget(self._tree)
        column.addStretch(1)
        app.renderer.themed(self, self.paint_colours)

    def paint_colours(self) -> None:
        renderer = self._app.renderer
        ink = renderer.theme(ForegroundColour)
        muted = renderer.theme(MutedColour)
        btn_bg = renderer.theme(TreeDisclosureToneColour)
        btn_hover = renderer.theme(TreeDisclosureHoverToneColour)
        self.setStyleSheet(
            "QScrollArea#toad-thread-comms-panel, QWidget#toad-thread-comms-body,"
            " QWidget#toad-thread-comms-checks { background: transparent; border: none; }"
            f"QLabel#toad-thread-comms-context {{ color: {muted}; }}"
            f"QToolButton#toad-thread-shadow-toggle {{"
            f" background-color: {btn_bg}; color: {ink}; border: none; border-radius: 3px;"
            f" padding: 2px 8px; }}"
            f"QToolButton#toad-thread-shadow-toggle:hover {{ background-color: {btn_hover}; }}"
            + _scrollbar_qss(renderer)
        )
        self._relayout_checks(force=True)
        self._tree.fit_rows()

    def _relayout_checks(self, *, force: bool = False) -> None:
        avail = max(0, self.viewport().width() - 2 * UiGap.frame)
        stacked = avail < self._shadow_button.sizeHint().width() + 140
        direction = QBoxLayout.Direction.TopToBottom if stacked else QBoxLayout.Direction.LeftToRight
        if self._context_row.direction() != direction:
            self._context_row.setDirection(direction)
            self._context_row.setStretch(0, 0 if stacked else 1)
            self._context_row.setAlignment(
                self._shadow_button,
                Qt.AlignmentFlag.AlignLeft if stacked else Qt.AlignmentFlag.AlignVCenter,
            )
        checks = tuple(self._checks.values())
        if not checks:
            return
        max_w = max(check.sizeHint().width() for check in checks)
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

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self._relayout_checks()

    def showEvent(self, event) -> None:  # type: ignore[override]
        super().showEvent(event)
        self._relayout_checks()
        self._tree.fit_rows()
        self.schedule_row_ages()

    def hideEvent(self, event) -> None:
        self.stop_row_ages()
        super().hideEvent(event)

    def row_ages_visible(self) -> bool:
        return self.isVisible()

    def retire(self) -> None:
        super().retire()
        if self.head._read is not None and not self.head._read.done():
            self.head._read.cancel()
        self.stop_row_ages()
        self._tree.retire_all()

    def bind(self, view) -> None:
        """Follow ``view``: the head reads its thread again, then apply any cached snapshot
        for this thread immediately so reopening the right sidebar never flashes 'No thread'
        before the async refresh settles."""
        self.head.identity_changed(view.sidebar_thread_identity)
        self.head.setVisible(view.sidebar_relationship_identity.show_thread_controls)
        self._shadow_button.setVisible(view.sidebar_relationship_identity.show_thread_controls)
        super().bind(view)
        identity = self.source_identity
        cached = self.cached_relationship_snapshot(identity)
        if cached is not None:
            self._apply(cached)
        elif identity != self._snapshot_identity and self._snapshot is None:
            # Avoid flashing stale "No thread" text during the open slide while loading a real thread.
            self._context.setText("Loading relationships…")

    @property
    def source_identity(self):
        return self._view.sidebar_relationship_identity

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
        if self._snapshot is not None and self._snapshot_identity == self.source_identity:
            self._apply(self._snapshot)
        else:
            self.present()

    def present(self, *, force: bool = False) -> None:
        if force:
            self._revision = None
        self._sync_checks()
        asyncio.ensure_future(self._refresh())

    async def _refresh_owner(self, identity, **kwargs) -> None:
        await self.refresh_relationship_owner(
            self._app.coordination_access,
            self._app.preparation,
            identity,
            still_current=lambda: identity == self.source_identity,
        )

    def reapply_unchanged_snapshot(self, snapshot: CommsRelationshipSnapshot) -> None:
        self._tree.present_snapshot(snapshot, self._search)

    async def apply_relationship_snapshot(
        self, snapshot: CommsRelationshipSnapshot, *, still_current
    ) -> None:
        self._apply(snapshot)

    def show_source_unavailable(self, text: str) -> None:
        self.clear_relationship_snapshot()
        self._context.setText(text)
        self._shadow_button.setText(self.DEFAULT_SHADOW_BUTTON_LABEL)
        self._shadow_button.setEnabled(False)
        self._tree.clear_snapshot()

    def _apply(self, snapshot: CommsRelationshipSnapshot) -> None:
        self._snapshot = snapshot
        self._context.setText(self.context_line(snapshot))
        self._context.setToolTip(self.context_tooltip(snapshot))
        self._shadow_button.setText(self.shadow_button_label(snapshot))
        self._shadow_button.setEnabled(True)
        self.sort.update_groups(snapshot.sortable_groups)
        self._tree.present_snapshot(snapshot, self._search)

    def open_relationship_row(self, group: type[RelationshipGroup], entry: RelationshipEntry) -> None:
        asyncio.ensure_future(
            self.open_current_relationship(
                self._app.coordination_access, self._app.preparation, group, entry
            )
        )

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

    def notify_comms_warning(self, message: str) -> None:
        self._app.show_warning(message, "Comms")

    def refresh_after_changed_entry(self) -> None:
        self.present(force=True)

    def select_relationship_target(self, target) -> None:
        self._app.open_target(target)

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


class ThreadCommsPanelDeferredSidebarPanel(DeferredSidebarPanel):
    @classmethod
    def build(cls, pane) -> QtThreadCommsPanel:
        panel = QtThreadCommsPanel(pane.app, pane._search, pane)
        panel.setVisible(False)
        panel.bind(pane._view)
        return panel
