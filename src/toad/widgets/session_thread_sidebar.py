"""Session side panels retain reader position while their view is parked."""
from __future__ import annotations
from abc import abstractmethod
from pathlib import Path
from weakref import ref
from agent_comms.projects.checkout_changes_wire import (
    BranchDiffScope,
    CheckoutChanges,
    WorkingTreeDiffScope,
)
from agent_comms.transport.request import CoreAccess
from metaclass_registry.declared_family import DeclaredFamily
from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.events import Show
from textual.widget import Widget
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import WorkerCancelled
from toad.client.changes_panel import ChangesPanelView
from toad.client.presentation_budget import NativePresentation
from toad.client.project_tree_intent import NO_TREE_INTENT, TreeIntent
from toad.plan import PlanItem
from toad.session_scope import ThreadIdentityScope
from toad.thread_identity import SessionIdentity
from toad.thread_sidebar_declarations import (
    ChangesSidebarPanel,
    CommsSidebarPanel,
    ContextSidebarPanel,
    PlanSidebarPanel,
    ProjectSidebarPanel,
    TerminalSidebarPanel,
    TasksSidebarPanel,
    ThreadSidebarPanelBody,
)
from toad.widgets.context_explorer import ContextExplorer
from toad.widgets.plan import Plan
from toad.widgets.side_bar import (
    AbsentPanels,
    LazyThreadSidebar,
    PanelHydration,
    PanelMenu,
    SideBar,
)
from toad.widgets.project_panel import NO_PROJECT_VIEW, ProjectPanel
from toad.widgets.sidebar_panel import SidebarPanelWidget, VerticalSidebarPanel
from toad.widgets.terminal_panel import TerminalPanel
from toad.widgets.tasks_panel import TasksPanel
from toad.widgets.thread_comms import (
    RelationshipSort,
    RelationshipTreeState,
    ThreadCommsSidebar,
)


class ChangesPanel(ChangesPanelView, VerticalSidebarPanel):
    """Textual right-sidebar Changes & Diff panel inheriting shared ``ChangesPanelView``."""

    def __init__(self, checkout: Path) -> None:
        super().__init__()
        self.init_changes_view(checkout)
        self._file_paths: list[str] = [""]

    def compose(self) -> ComposeResult:
        yield Static("Loading changes…", id="changes-header")
        with Horizontal(id="changes-scope-bar"):
            yield Button("Working tree", id="changes-scope-wt")
            yield Button("Branch vs main", id="changes-scope-branch")
            yield Button("↻", id="changes-refresh")
        yield OptionList(id="changes-files")
        with VerticalScroll(id="changes-diff-scroll"):
            yield Static("", id="changes-diff", markup=False)
        yield Input(placeholder="Commit message…", id="changes-commit-input")
        with Horizontal(id="changes-actions-bar"):
            yield Button("Commit", id="changes-commit")
            yield Button("Push", id="changes-push")
            yield Button("Open PR", id="changes-pr")
            yield Button("Snapshot", id="changes-snapshot")
            yield Button("Restore", id="changes-restore")
            yield Button("Remove WT", id="changes-remove-wt")
        yield Static("", id="changes-status")

    def changes_core(self) -> CoreAccess:
        return self.app.coordination_access.open_current().core

    def run_changes_work(self, coro, *, group: str, exclusive: bool = False) -> None:
        if self.is_mounted:
            self.run_worker(coro, exclusive=exclusive, group=group)

    def changes_input_text(self) -> str:
        return self.query_one("#changes-commit-input", Input).value

    def clear_changes_input(self) -> None:
        self.query_one("#changes-commit-input", Input).value = ""

    @on(Show)
    def _on_show(self) -> None:
        self.trigger_refresh()

    @on(Button.Pressed, "#changes-scope-wt")
    def _pick_working_tree(self) -> None:
        self.pick_diff_scope(WorkingTreeDiffScope)

    @on(Button.Pressed, "#changes-scope-branch")
    def _pick_branch(self) -> None:
        self.pick_diff_scope(BranchDiffScope)

    @on(Button.Pressed, "#changes-refresh")
    def _on_refresh_pressed(self) -> None:
        self.trigger_refresh()

    @on(OptionList.OptionSelected, "#changes-files")
    def _on_file_picked(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if 0 <= idx < len(self._file_paths):
            self.pick_selected_file(self._file_paths[idx])

    @on(Button.Pressed, "#changes-commit")
    def _on_commit_pressed(self) -> None:
        self.trigger_commit()

    @on(Button.Pressed, "#changes-push")
    def _on_push_pressed(self) -> None:
        self.trigger_push()

    @on(Button.Pressed, "#changes-pr")
    def _on_pr_pressed(self) -> None:
        self.trigger_create_pr()

    @on(Button.Pressed, "#changes-snapshot")
    def _on_snapshot_pressed(self) -> None:
        self.trigger_save_snapshot()

    @on(Button.Pressed, "#changes-restore")
    def _on_restore_pressed(self) -> None:
        self.trigger_restore_latest()

    @on(Button.Pressed, "#changes-remove-wt")
    def _on_remove_wt_pressed(self) -> None:
        self.trigger_remove_worktree()

    def apply_changes_presentation(
        self,
        changes: CheckoutChanges,
        *,
        header: str,
        file_rows: tuple[tuple[str, str], ...],
        selected_row: int,
        diff_text: str,
    ) -> None:
        if not self.is_mounted:
            return
        self.query_one("#changes-header", Static).update(header)
        options = self.query_one("#changes-files", OptionList)
        options.clear_options()
        self._file_paths = [path for path, _label in file_rows]
        for _path, label in file_rows:
            options.add_option(Option(label))
        self.query_one("#changes-diff", Static).update(diff_text)

    def set_changes_status(self, message: str) -> None:
        if self.is_mounted:
            self.query_one("#changes-status", Static).update(message)


class SessionPanel[W: SidebarPanelWidget](ThreadSidebarPanelBody, DeclaredFamily, affix="SessionPanel"):
    """Only small reader intent survives; the panel is a view of Core state. Identity
    (heading / panel_id / collapsed / flex) comes from `panel_type` in
    `toad.thread_sidebar_declarations`."""
    @property
    def collapsed(self) -> bool:
        return self.panel_type.collapsed

    @property
    def flex(self) -> bool:
        return self.panel_type.flex

    @property
    def panel_id(self) -> str | None:
        return self.panel_type.panel_id

    @abstractmethod
    def make_widget(self, screen) -> W: ...

    def make_header(self) -> Widget | None:
        return None

    def compose_panel(self, screen) -> SideBar.Panel:
        return SideBar.Panel.from_spec(
            self.panel_spec(), self.make_widget(screen), header_control=self.make_header(),
        )

    def capture(self, widget: W) -> None:
        """Stateless projections have no independent state to retain."""


class ThreadDetailsPanel[W: SidebarPanelWidget](SessionPanel[W], declared_name=None):
    """The panels a DM or conversation view shows as well as a session view."""


class CommsSessionPanel(ThreadDetailsPanel[ThreadCommsSidebar]):
    panel_type = CommsSidebarPanel

    def __init__(self) -> None:
        self.states: dict[SessionIdentity, RelationshipTreeState] = {}

    def make_widget(self, screen) -> ThreadCommsSidebar:
        return ThreadCommsSidebar(states=self.states)

    def make_header(self) -> RelationshipSort:
        return RelationshipSort()


class PlanSessionPanel(SessionPanel[Plan]):
    panel_type = PlanSidebarPanel

    def __init__(self) -> None:
        self.entries: list[PlanItem] = []

    def make_widget(self, screen) -> Plan:
        return Plan(self.entries)

    def update(self, sidebar, entries: list[PlanItem]) -> None:
        self.entries = entries
        if sidebar.panels_loaded:
            plan = next(panel.widget for owner, panel in zip(sidebar._panel_owners, sidebar.panels)
                        if owner is self)
            plan.entries = entries
            if entries:
                sidebar.reveal_panel(plan)


class ProjectSessionPanel(SessionPanel[ProjectPanel]):
    panel_type = ProjectSidebarPanel

    def __init__(self) -> None:
        self.intent: TreeIntent = NO_TREE_INTENT

    def make_widget(self, screen) -> ProjectPanel:
        screen._project_panel = ProjectPanel(screen.project_path.path, intent=self.intent)
        return screen._project_panel

    def capture(self, widget: ProjectPanel) -> None:
        self.intent = widget.capture_intent()


class ChangesSessionPanel(ThreadDetailsPanel[ChangesPanel]):
    panel_type = ChangesSidebarPanel

    def make_widget(self, screen) -> ChangesPanel:
        return ChangesPanel(screen.project_path.path)


class TerminalSessionPanel(ThreadDetailsPanel[TerminalPanel]):
    panel_type = TerminalSidebarPanel

    def make_widget(self, screen) -> TerminalPanel:
        return TerminalPanel(screen.project_path.path)


class TasksSessionPanel(ThreadDetailsPanel[TasksPanel]):
    panel_type = TasksSidebarPanel

    def make_widget(self, screen) -> TasksPanel:
        return TasksPanel(screen)


class ContextSessionPanel(SessionPanel):
    """The last right-sidebar panel; only reader intent survives retirement."""
    panel_type = ContextSidebarPanel

    def __init__(self):
        self.intents = {}

    def make_widget(self, screen):
        return ContextExplorer(intents=self.intents)


class ConversationThreadSidebar(ThreadIdentityScope, LazyThreadSidebar):
    """The conversation declares its panels; a channel's Comms panel reads that channel."""

    def __init__(self, screen):
        self._owner = ref(screen)
        super().__init__(state=screen._thread_sidebar_state)

    @property
    def sidebar_thread_identity(self):
        screen = self._owner()
        if screen is None:
            raise ReferenceError("The conversation sidebar owner has retired")
        return screen.sidebar_thread_identity

    @property
    def sidebar_relationship_identity(self):
        screen = self._owner()
        if screen is None:
            raise ReferenceError("The conversation sidebar owner has retired")
        return screen.sidebar_relationship_identity

    def _make_panels_step(self, screen):
        if screen is None:
            raise ReferenceError("The conversation sidebar owner has retired")
        panels = {member.panel_type: member for member in SessionPanel.members_with(SessionPanel)}
        return (panels[panel_type]().compose_panel(screen)
                for panel_type in screen.conversation.sidebar_panel_types())


class SessionThreadSidebar(LazyThreadSidebar, NativePresentation):
    """Keep warm panels until eviction releases their widgets."""

    def __init__(self, screen) -> None:
        self._owner = ref(screen)
        self._panel_owners = tuple(member() for member in SessionPanel.members_with(SessionPanel))
        self.plan = next(owner for owner in self._panel_owners if isinstance(owner, PlanSessionPanel))
        super().__init__(state=screen._thread_sidebar_state)

    @property
    def retained_widget_count(self) -> int:
        return 1 + self.descendant_count if self.panels_loaded else 0



    async def prepare_presentation(self) -> None:
        self.schedule_hydration()

    async def _cancel_panel_workers(self) -> None:
        for worker in PanelHydration.cancel_all(self):
            try:
                await worker.wait()
            except WorkerCancelled:
                pass

    async def retire_presentation(self, screen) -> None:
        if not self.panels_loaded:
            # A partial mount is discarded rather than parked as a complete view.
            await self.evict(screen)
            return
        await self._cancel_panel_workers()
        for panel in self.panels:
            panel.widget.sidebar_visibility_changed()

    async def evict(self, screen) -> None:
        """Release panels on eviction or close, preserving their reader position."""
        await self._cancel_panel_workers()
        for menu in self.query(PanelMenu):
            await menu.release()
        self.navigation.panel_scroll_y = self.panels_viewport.scroll_y
        self.capture_panels(screen)
        await self.content_stack.remove_children()
        self.new_shell()
        self.panels.clear()
        self.panel_state = AbsentPanels()
        self.invalidate_controls()

    async def panels_hydrated(self) -> None:
        screen = self._owner()
        self.plan.update(self, self.plan.entries)
        self.call_after_refresh(self.panels_viewport.scroll_to, y=self.navigation.panel_scroll_y,
                                animate=False, immediate=True)
        if screen is not None:
            await screen.app.workspace_chrome.native.reconcile(screen)

    def update_plan(self, entries: list[PlanItem]) -> None:
        """Absent panels consume the latest source value, never a replay buffer."""
        self.plan.update(self, entries)

    def capture_panels(self, screen) -> None:
        for owner, panel in zip(self._panel_owners, self.panels):
            owner.capture(panel.widget)
        screen._project_panel = NO_PROJECT_VIEW

    def _make_panels_step(self, screen):
        if screen is None:
            raise ReferenceError("The session sidebar owner has retired")
        return (owner.compose_panel(screen) for owner in self._panel_owners)
