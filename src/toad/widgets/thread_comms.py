"""Owner-scoped right-sidebar communication and explicitly declared work links."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from agent_comms.registry.relationship_store import (
    NamedEntry,
    PersonEntry,
    UnavailableEntry,
)
from agent_comms.registry.thread_views import ThreadView

from collections.abc import Callable

from agent_comms.messaging.display_order import ThreadSort
from agent_comms.registry.relationships import (
    RelationshipEntry,
    RelationshipGroup,
    CommsRelationshipSnapshot,
)
from agent_comms.ui_model.message_category import MessageCategory
from agent_comms.ui_model.sidebar import ThreadRowModel
from agent_comms.ui_model.unread import UnobservedUnread
from metaclass_registry.mro_dispatch import handles
from formbridge.key_declarations import TextEntryMode
from textual import on
from textual.content import Content

from textual.events import Mount, Show, Unmount
from textual.geometry import Region

from textual.widgets import Static

from toad.category_filter import CategoryFilterView
from toad.client.connection import Observing
from toad.client.coordination_panel import CoordinationStateReport, CoordinationStatusView
from toad.client.relationship_row_menu import entry_target
from toad.client.sidebar_lines import RelationshipLine
from toad.widgets.comms_menu import ActionMenu
from toad.core import events as core_events
from toad.native_style import (
    AutoHeight,
    Borderless,
    ClipOverflow,
    MutedText,
    NoMargin,
    NoPadding,
    NoWrap,
    OneRow,
    TransparentBackground,
)
from toad.navigation_target import NavigationTarget, SelectTarget
from toad.session_scope import SessionScope, ThreadIdentityScope
from toad.sidebar_rows import RowAge
from toad.sidebar_changes import SidebarChange
from toad.sidebar_contracts import RelationshipMemberRows
from toad.sidebar_model_view import SidebarModelView
from toad.thread_identity import SessionIdentity, ThreadIdentity
from toad.widget_actions import OpensSelected, WidgetAction
from toad.widgets.checkbox import Checkbox
from toad.widgets.comms_sidebar import ThreadStatusRow
from toad.client.sort_control import RelationshipOrder
from toad.client.sort_control import ThreadSortForm
from toad.widgets.session_sort import SortControl
from toad.widgets.side_bar import (
    SideBar,
    SidebarPanelHost,
)
from toad.widgets.sidebar_tree import (
    GroupTitle,
    SearchFollower,
    SelectsTargets,
    SidebarGroup,
)
from toad.widgets.thread_identity import ShowsThreadIdentity
from toad.worker_group import WorkerGroup


class RelationshipRowPresentation(WorkerGroup):
    """Presents the selected relationship row; a newer selection supersedes one running."""

    exclusive = True


from toad.client.relationship_tree_state import (  # noqa: E402
    RelationshipEntryModelPresenter,
    RelationshipPanel,
    RelationshipTreeState,
)


class RelationshipSort(RelationshipOrder, SortControl[ThreadSort]):
    def __init__(self):
        super().__init__(ThreadSortForm, "relationships")

    async def order_writer(self):
        tree = self.query_ancestor(SidebarPanelHost).query_one(ThreadCommsSidebar)
        identity, generation = tree.thread_identity, tree._generation
        snapshot = tree._snapshot
        if snapshot is None:
            raise ValueError("Relationship ordering is not available yet")
        groups = snapshot.sortable_groups

        async def write(order: type[ThreadSort]):
            service = await tree.relationship_source(identity)
            if (
                service is None
                or generation != tree._generation
                or identity != tree.thread_identity
            ):
                return
            try:
                await self.write_relationship_order(self.app.preparation, service, identity, groups, order)
            finally:
                if (
                    generation == tree._generation
                    and identity == tree.thread_identity
                ):
                    tree.refresh_relationships(force=True)

        return write


class ViewAction(WidgetAction, affix="Action"):
    pass


class CopyIdentityAction(ViewAction):
    title = 'Copy name'
    keys = {TextEntryMode: ('ctrl+c',)}

    def apply(self, context: RelationshipRow) -> None:
        context.app.copy_to_clipboard(context.target_name)



@dataclass(frozen=True)
class RowPresentation(RelationshipEntryModelPresenter[None]):
    """How one Textual relationship row shows each kind of entry."""

    row: RelationshipRow
    changed: bool
    threads: Mapping[str, ThreadRowModel]

    def thread_rows(self) -> Mapping[str, ThreadRowModel]:
        return self.threads

    def person_with_model(self, entry: PersonEntry, model: ThreadRowModel) -> None:
        RelationshipRowPresentation.cancel_all(self.row)
        self.row._show_person(entry, model)

    def person_without_model(self, entry: PersonEntry, person: ThreadView) -> None:
        if self.changed:
            RelationshipRowPresentation.run_on(self.row, self.row._present_person(entry, person))

    def named(self, entry: NamedEntry) -> None:
        if self.changed:
            self.row.set_label(entry.target)
        self.row.show_name_tooltip(entry)

    def unavailable(self, entry: UnavailableEntry) -> None:
        self.row.retire_thread_row()
        self.row.update(Content(f"? {entry.target}\n  Unavailable · Ctrl+C copies name"), layout=False)
        self.row.show_name_tooltip(entry)

class RelationshipRow(RelationshipLine, ThreadStatusRow, actions=(CopyIdentityAction,)):
    available = True
    entry: RelationshipEntry | None = None

    def present(self, entry, threads) -> None:
        previous, self.entry = self.entry, entry
        self.available, self.target = entry.available, entry_target(entry)
        entry.present(RowPresentation(self, previous != entry, threads))

    def show_name_tooltip(self, entry: RelationshipEntry) -> None:
        self.tooltip = Content(f"{entry.target}\n{entry.detail}") if entry.detail else entry.target

    def _show_person(self, entry, model):
        self.show(model, age=RowAge.of(entry.sort_timestamp))
        if entry.detail:
            self.tooltip = Content(f"{entry.target}\n{entry.detail}")

    async def _present_person(self, entry: PersonEntry, person: ThreadView) -> None:
        model = await self.app.preparation.run_thread(
            ThreadRowModel.of, person, UnobservedUnread()
        )
        if self.entry == entry:
            self._show_person(entry, model)


    def open_selected(self) -> None:
        tree = self.query_ancestor(ThreadCommsSidebar)
        tree.remember_row(self)
        if not self.available:
            self.notify(
                "This historical thread is unavailable. Ctrl+C copies its name.",
                title="Comms",
            )
            return
        tree.request_navigation(self)

class RelationshipEmpty(MutedText, OneRow, Static):
    """An expanded group's explanation that it lists nobody."""


class CoordinationStatus(CoordinationStatusView, MutedText, NoPadding, ShowsThreadIdentity, Static):
    """The Comms panel's head: which bus, which thread and what runs it, refreshed when the
    sidebar's thread identity changes."""

    def start_read(self, read) -> None:
        self.run_worker(read, group="coordination", exclusive=True)

    def show_report(self, report: CoordinationStateReport) -> None:
        label, root, persistence = report.wire_line()
        self.update(Content.assemble(
            label, (root, "$text"), (persistence, "$success"), "\n" + report.detail_lines()))
        self.tooltip = report.tooltip_text()


class RelationshipContext(ClipOverflow, MutedText, NoWrap, Static):
    """What the relationship rows were read from, clipped to one line."""


class ShadowToggle(OneRow, NoPadding, Static):
    """Compact click target that opens the shared shadow-watch toggle menu in Textual."""

    DEFAULT_CSS = """
    ShadowToggle {
        width: auto;
        color: $text;
        background: $boost;
        padding: 0 1;
        margin: 0 0 1 0;
    }
    ShadowToggle:hover {
        background: $surface-lighten-1;
    }
    """

    def on_click(self, event) -> None:
        event.stop()
        sidebar = self.query_ancestor(ThreadCommsSidebar)
        sidebar.open_shadow_picker(event.screen_offset)



class MessageFilter(
    TransparentBackground,
    Borderless,
    OneRow,
    NoPadding,
    NoMargin,
    Checkbox,
):
    """One compact category toggle for the conversation's visible messages."""




class RelationshipRows(RelationshipMemberRows, SidebarGroup[RelationshipRow]):
    def __init__(self, model: RelationshipGroup, expanded: bool):
        self.model = model
        super().__init__(
            GroupTitle(Content(model.title)),
            expanded=expanded,
            id=f"relationships-{type(model).declared_name}",
        )

    def members_visibility_changed(self, previous: bool, expanded: bool) -> None:
        state = self.query_ancestor(ThreadCommsSidebar).view_state
        state.expanded[type(self.model)] = expanded

    @property
    def member_keys(self):
        return self.model.entries

    def present(self, model: RelationshipGroup) -> None:
        previous, self.model = self.model, model
        if tuple(previous.entries.items()) != tuple(model.entries.items()):
            changed = frozenset(
                t
                for t in model.entries
                if t not in previous.entries or previous.entries[t] != model.entries[t]
            )
            self.sync_members(changed=changed)

    def accepts_members(self) -> bool:
        return (
            super().accepts_members()
            and self.query_ancestor(ThreadCommsSidebar).accepts_observation()
        )

    def keys_for_threads(self, names: frozenset[str]) -> frozenset[str]:
        return frozenset(
            entry.identity for entry in self.model.entries.values() if entry.names_thread_in(names)
        )

    def new_row(self, key: str):
        entry = self.model.entries[key]
        return RelationshipRow(entry_target(entry), entry.target)

    def show_member(self, key: str, row: RelationshipRow) -> None:
        entry = self.model.entries[key]
        row.present(entry, self.query_ancestor(ThreadCommsSidebar).model_state.shown.threads.rows)

    def ready_for_member_sync(self) -> bool:
        return self.accepts_members()

    def before_member_sync(self) -> None:
        empty = self.query_one_optional(RelationshipEmpty)
        if (self.model.entries or not self.expanded) and empty is not None:
            empty.remove()
        if self.expanded and not self.model.entries and empty is None:
            self.mount(RelationshipEmpty(self.model.empty_text))

    def after_member_sync(self) -> None:
        self.query_ancestor(ThreadCommsSidebar).apply_selection()


class ThreadCommsSidebar(
    RelationshipPanel,
    AutoHeight,
    ShowsThreadIdentity,
    SidebarModelView,
    SearchFollower,
    SelectsTargets,
    OpensSelected,
):

    def __init__(
        self,
        *,
        states: dict[SessionIdentity, RelationshipTreeState] | None = None,
    ):
        super().__init__()
        self._generation = 0
        self._refresh_task = None
        self._filter_view = None
        self._filter_controls: dict[Checkbox, type[MessageCategory]] = {}
        self.init_relationship_panel(states)
        self.groups: dict[type[RelationshipGroup], RelationshipRows] = {}
        self._cleared_lifetime = False


    @property
    def source_identity(self):
        return self.query_ancestor(ThreadIdentityScope).sidebar_relationship_identity

    async def relationship_source(self, identity: ThreadIdentity) -> Observing | None:
        return await self.observed_source(self.app.coordination_access, self.app.preparation,
                                          identity.root_path)

    def show_source_unavailable(self, text: str) -> None:
        self.query_one(RelationshipContext).update(Content(text), layout=False)
        self.query_one(ShadowToggle).update(Content(self.DEFAULT_SHADOW_BUTTON_LABEL), layout=False)


    def compose(self):
        yield CoordinationStatus()
        yield RelationshipContext(markup=False)
        yield ShadowToggle(self.DEFAULT_SHADOW_BUTTON_LABEL, markup=False)
        self._filter_controls.clear()
        for category in MessageCategory.members_with(MessageCategory):
            checkbox = MessageFilter(
                category.label,
                id=f"filter-{category.declared_name}",
                compact=True,
            )
            self._filter_controls[checkbox] = category
            yield checkbox

    @on(Mount)
    def on_mount(self):
        # Core observations update the snapshot; its next age boundary only rewords rows.
        self._sync_filter_control()
        self.refresh_relationships()

    @on(Show)
    def on_show(self):
        if not self._presentation_visible():
            return
        # Background tabs retain their source and per-view filter state. Apply
        # the latest owner/selection once they become visible rather than doing
        # seven checkbox queries on every global update in every hidden tab.
        self._sync_filter_control()
        self.refresh_relationships()

    @on(Unmount)
    def on_unmount(self):
        self.stop_row_ages()
        self._generation += 1
        if self._refresh_task is not None:
            self._refresh_task.cancel()

    def _sync_thread_controls(self) -> None:
        visible = self.source_identity.show_thread_controls
        self.query_one(CoordinationStatus).display = visible
        self.query_one(ShadowToggle).display = visible

    def identity_changed(self, identity: SessionIdentity) -> None:
        self._sync_thread_controls()
        self._reset_relationships()
        self.query_one(RelationshipContext).update(Content(), layout=False)
        self.refresh_relationships(force=True)

    def _reset_relationships(self) -> None:
        self._generation += 1
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            self._refresh_task = None
        self.clear_relationship_snapshot()
        self._cleared_lifetime = True
        # Old-root rows are hidden immediately, before a new query can finish.
        for group in self.groups.values():
            group.display = False

    def accepts_observation(self) -> bool:
        identity = self.source_identity
        return self.panel_visible and self.model_state.serves(identity.root_path)

    def sync(self, *, change: SidebarChange, reorder: bool = False) -> None:
        change.apply_relationships(self.navigation_groups)

    def row_ages_visible(self) -> bool:
        return self._presentation_visible()

    def reapply_unchanged_snapshot(self, snapshot: CommsRelationshipSnapshot) -> None:
        """Reword retained rows without rebuilding groups or reading Core again."""
        for group in self.groups.values():
            if group.members_visible:
                for key, row in group.rows.items():
                    group.show_member(key, row)

    def _presentation_visible(self) -> bool:
        return (
            self.is_attached
            and self.screen.is_current
            and self.query_ancestor(SideBar).presentation_visible
            and self.panel_visible
        )

    @handles(core_events.OpenTabsChanged, core_events.SessionSelected)
    async def _session_changed(self, event: core_events.OpenTabsChanged | core_events.SessionSelected) -> None:
        if not self._presentation_visible():
            return
        self._sync_filter_control()
        self.refresh_relationships()

    @handles(core_events.CoordinationObserved)
    async def _observed(self, event: core_events.CoordinationObserved) -> None:
        if not self._presentation_visible():
            return
        self.refresh_relationships()

    def _sync_filter_control(self):
        view = self.query_ancestor(SessionScope).query_one_optional(CategoryFilterView)
        checkboxes = tuple(self.query(Checkbox))
        for checkbox in checkboxes:
            checkbox.display = view is not None
        if view is not None:
            if self._filter_view is not view:
                self._filter_view = view
                self.watch(view, "visible_categories", self._sync_filter_control)
            with self.prevent(Checkbox.Changed):
                for checkbox in checkboxes:
                    checkbox.value = (
                        self._filter_controls[checkbox] in view.visible_categories
                    )

    @on(Checkbox.Changed)
    def filter_changed(self, event):
        event.stop()
        if self._filter_view is not None:
            category = self._filter_controls.get(event.checkbox)
            if category is not None:
                self._filter_view.set_category(category, event.value)

    def _visible(self):
        return (
            self.is_attached
            and self.screen.is_current
            and self in self.screen._compositor.visible_widgets
            and self.panel_visible
        )

    def refresh_relationships(self, *, force=False):
        if force:
            self._revision = None
        if not self.is_mounted or not self._visible():
            return
        if self._refresh_task is not None and not self._refresh_task.is_finished:
            return
        self._refresh_task = self.run_worker(
            self._refresh(generation=self._generation), group="relationships"
        )

    def show_detached_owner(self, text: str) -> None:
        self.query_one(RelationshipContext).update(Content(text), layout=False)

    async def _refresh_owner(self, identity: ThreadIdentity, *, generation) -> None:
        await self.refresh_relationship_owner(
            self.app.coordination_access,
            self.app.preparation,
            identity,
            still_current=lambda: generation == self._generation and self.is_attached,
        )

    async def apply_relationship_snapshot(
        self, snapshot: CommsRelationshipSnapshot, *, still_current
    ) -> None:
        self._sync_thread_controls()
        if self._cleared_lifetime and self.groups:
            # Owner/root replacement is a new source lifetime. Do not
            # adopt same-named native rows from the hidden previous tree.
            await self.remove_children(list(self.groups.values()))
            self.groups.clear()
            if not still_current():
                return
        self._cleared_lifetime = False
        models = snapshot.groups_by_type
        absent = self.groups.keys() - models.keys()
        context = self.query_one(RelationshipContext)
        context.update(Content(self.context_line(snapshot)), layout=False)
        context.tooltip = self.context_tooltip(snapshot)
        self.query_one(ShadowToggle).update(
            Content(self.shadow_button_label(snapshot)), layout=False
        )
        control = self.query_ancestor(SidebarPanelHost).query_one_optional(
            RelationshipSort
        )
        if control is not None:
            control.update_groups(snapshot.sortable_groups)
        with self.reconcile_members():
            for group_identity, model in models.items():
                group = self.groups.get(group_identity)
                if group is None:
                    # A new group reconciles once composed (on_mount).
                    group = self.groups[group_identity] = RelationshipRows(
                        model, self.view_state.expanded.get(group_identity, True)
                    )
                    await self.mount(group)
                    if not still_current():
                        return
                group.display = True
                group.expanded = self.view_state.expanded.get(group_identity, True)
                group.present(model)
        if absent:
            await self.remove_children([self.groups.pop(key) for key in absent])

    @property
    def member_keys(self):
        return (
            (
                entry.identity
                for model in self._snapshot.groups
                for entry in model.entries.values()
            )
            if self._snapshot is not None
            else ()
        )

    @property
    def navigation_groups(self):
        return self.groups.values()

    @property
    def selection_state(self):
        return self.view_state

    def selection_for(self, row):
        return type(row.query_ancestor(RelationshipRows).model), row.entry.identity

    def selection_group_key(self, selection):
        return selection[0]

    def row_in_group(self, group, selection):
        return group.rows.get(selection[1]) if group.members_visible else None

    @property
    def navigation_root(self):
        return self.thread_identity.root_path

    def notify_comms_warning(self, message: str) -> None:
        self.notify(message, title="Comms", severity="warning")

    def refresh_after_changed_entry(self) -> None:
        self.refresh_relationships(force=True)

    def select_relationship_target(self, target) -> None:
        self.publish_core(SelectTarget(target))

    def open_target(self, target: NavigationTarget):
        self.open_relationship_target(self.app.coordination_access, target)

    def request_navigation(self, row, *, entry=None, generation=None):
        if not row.is_attached:
            return
        expected = row.entry if entry is None else entry
        observed_generation = self._generation if generation is None else generation
        group = type(row.query_ancestor(RelationshipRows).model)
        self.run_worker(self._navigate_current(group, expected, observed_generation))

    async def _navigate_current(self, group_key, expected, generation):
        await self.open_current_relationship(
            self.app.coordination_access,
            self.app.preparation,
            group_key,
            expected,
            still_current=lambda: (
                generation == self._generation
                and self.is_attached
                and self.screen.is_current
            ),
        )

    def relationship_opener(self, row: RelationshipRow) -> Callable[[], object]:
        entry, generation = row.entry, self._generation

        def open_selected():
            # Menus hold an identity, not a row index that live sorting or
            # root/owner rebinding can change before the user activates it.
            if generation == self._generation and row.is_attached and row.available:
                self.request_navigation(row, entry=entry, generation=generation)

        return open_selected

    def _run_shadow_toggle(self, target: str, enabled: bool) -> None:
        self.run_worker(
            self.toggle_shadow(self.app.coordination_access, self.app.preparation, target, enabled)
        )

    def open_shadow_picker(self, offset) -> None:
        self.run_worker(self._offer_shadow_picker(offset))

    async def _offer_shadow_picker(self, offset) -> None:
        entries = await self.read_shadow_picker(
            self.app.coordination_access,
            self.app.preparation,
            self._run_shadow_toggle,
        )
        if not entries:
            self.notify_comms_warning("No other agent threads available to shadow.")
            return
        ActionMenu.offer(self.screen, Region.from_offset(offset, (0, 0)), "Shadow / backseat", entries)
