"""Session side panels retain reader position while their view is parked."""
from weakref import ref
from textual.worker import WorkerCancelled
from toad.client.presentation_budget import NativePresentation
from toad.plan import PlanItem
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
)
from toad.widgets.project_panel import NO_PROJECT_VIEW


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
