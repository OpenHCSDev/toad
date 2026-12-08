"""Session side panels retain reader position while their view is parked."""
from typing import TYPE_CHECKING
from weakref import ref
from agent_comms.messaging.display_references import ThreadReferenceReader
from textual.worker import WorkerCancelled
from toad.client.presentation_budget import NativePresentation
from toad.plan import PlanItem
from toad.thread_identity import (
    LocalThreadIdentity,
    NoThreadIdentity,
    SessionIdentity,
    ThreadIdentity,
)
from toad.session_scope import ThreadIdentityScope
from toad.widgets.side_bar import (
    AbsentPanels,
    LazyThreadSidebar,
    PanelHydration,
    PanelMenu,
)
from toad.widgets.session_thread_panels import (
    PlanSessionPanel,
    SessionPanel,
    ThreadDetailsPanel,
)
from toad.widgets.project_panel import NO_PROJECT_VIEW

if TYPE_CHECKING:
    from toad.screens.main import MainScreen


class SidebarThreadIdentity(ThreadReferenceReader[SessionIdentity]):
    """A retired peer's old name must never address a replacement thread."""

    def __init__(self, root):
        self.root = root

    def current(self, reference):
        return ThreadIdentity(reference.incarnation, self.root)

    def retired(self, reference):
        return LocalThreadIdentity(f"{reference.name} (gone)")


class ConversationThreadSidebar(ThreadIdentityScope, LazyThreadSidebar):
    """A DM's original declared panels describe its peer; channels supply no thread."""

    def __init__(self, screen, threads):
        self.threads = threads
        self._owner = ref(screen)
        super().__init__(state=screen._thread_sidebar_state)

    @property
    def sidebar_thread_identity(self):
        screen = self._owner()
        if screen is None:
            raise ReferenceError("The conversation sidebar owner has retired")
        references = screen.app.coordination_access.observation.observed().sidebar.observation.thread_names()
        return next((references.thread(thread).read(SidebarThreadIdentity(screen.wire_root))
                     for thread in self.threads), NoThreadIdentity())

    def _make_panels_step(self, screen):
        if screen is None:
            raise ReferenceError("The conversation sidebar owner has retired")
        return (member().compose_panel(screen) for thread in self.threads
                for member in SessionPanel.members_with(ThreadDetailsPanel))


class SessionThreadSidebar(LazyThreadSidebar, NativePresentation):
    """Keep warm panels until eviction releases their widgets."""

    def __init__(self, screen: MainScreen) -> None:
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

    async def retire_presentation(self, screen: MainScreen) -> None:
        if not self.panels_loaded:
            # A partial mount is discarded rather than parked as a complete view.
            await self.evict(screen)
            return
        await self._cancel_panel_workers()
        for panel in self.panels:
            panel.widget.sidebar_visibility_changed()

    async def evict(self, screen: MainScreen) -> None:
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

    def capture_panels(self, screen: MainScreen) -> None:
        for owner, panel in zip(self._panel_owners, self.panels):
            owner.capture(panel.widget)
        screen._project_panel = NO_PROJECT_VIEW

    def _make_panels_step(self, screen):
        if screen is None:
            raise ReferenceError("The session sidebar owner has retired")
        return (owner.compose_panel(screen) for owner in self._panel_owners)
