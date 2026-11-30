"""Logical session membership; Textual owns only the persistent native frame."""

from toad.screens.welcome import WelcomeScreen
from toad.screens.workspace import SessionHost, WorkspaceScreen
from abc import ABC, abstractmethod
from dataclasses import dataclass
from collections.abc import Callable
from pathlib import Path

from agent_comms.nominal.declared_family import DeclaredFamily
from toad.client.connection import Observing
from toad.comms_host import CommsHost
from toad.session_host import NavigationHost, WorkspaceViews

from toad.constants import WELCOME
from toad.navigation_context import NavigationOwner, NoNavigationOwner
from toad.navigation_target import NavigationTarget, NoTarget
from toad.client.session_scope import NoSessionOrigin, SessionOrigin
from toad.session_scope import SessionScope
from toad.session_navigation import SessionNavigation
from toad.widget_actions import DeclaredWidgetActions
from toad.widgets.side_bar import SideBar
from toad.workspace_chrome import WorkspaceChrome


class WorkspaceSource(DeclaredFamily, affix="WorkspaceSource"):
    """Owns the selected view, including closing it outside the workspace."""

    @abstractmethod
    def matches(self, view: SessionScope) -> bool: ...

    def current(self, view: SessionScope) -> bool:
        return False

    def shown(self, view: SessionScope) -> bool:
        return False

    def keyboard_scopes(self) -> tuple[DeclaredWidgetActions, ...]:
        """A detached source contributes no session keyboard controls."""
        return ()

    async def retire(self) -> WorkspaceSource:
        return self

    async def park_for_switch(self) -> WorkspaceSource:
        """Park for a warm tab switch.  Default: full retire."""
        return await self.retire()

    @abstractmethod
    def hide(self) -> None: ...

    @abstractmethod
    def commands(self) -> set: ...

    @abstractmethod
    def coordination_root(self): ...

    @abstractmethod
    def focus_sidebar_return(self) -> None: ...

    def publication(self, sessions: WorkspaceSessions) -> VisiblePublication:
        """A source that is not the active one publishes no view."""
        return VisiblePublication()

    @abstractmethod
    def navigation_owner(self, sessions: WorkspaceSessions) -> NavigationOwner:
        """The view the shared channels sidebar and DM entry points open through."""

    @abstractmethod
    def sidebars(self) -> tuple[SideBar, ...]:
        """Native sidebar membership belongs to this logical source."""
        ...


class DetachedWorkspaceSource(WorkspaceSource):
    view = None
    identity = "workspace"

    def matches(self, view):
        return False

    def hide(self) -> None:
        pass

    def commands(self):
        return set()

    def coordination_root(self):
        return None

    def focus_sidebar_return(self) -> None:
        """A detached workspace has no return target."""

    def navigation_owner(self, sessions: WorkspaceSessions) -> NavigationOwner:
        return NoNavigationOwner(sessions.app)

    def sidebars(self) -> tuple[SideBar, ...]:
        return ()


class BoundWorkspaceSource(WorkspaceSource):
    def __init__(self, view: SessionScope) -> None:
        self.view = view

    @property
    def identity(self):
        return self.view.id

    def matches(self, view):
        return self.view is view

    def navigation_owner(self, sessions: WorkspaceSessions) -> NavigationOwner:
        return self.view.navigation_owner

    async def retire(self):
        # Source retirement captures the departing reader from its committed
        # scene. Blurring or hiding first changes the widget's CSS state and
        # discards the document's source placement before its owner can take it.
        await self.view.retire_presentation()
        return ParkedWorkspaceSource(self.view)

    def hide(self) -> None:
        self.view.display = False

    def commands(self):
        return self.view.COMMANDS

    def coordination_root(self):
        return self.view.coordination_root

    def focus_sidebar_return(self) -> None:
        self.view.focus_sidebar_return()

    def sidebars(self) -> tuple[SideBar, ...]:
        return self.view.sidebars()

    def keyboard_scopes(self) -> tuple[DeclaredWidgetActions, ...]:
        return self.view.keyboard_scopes()


class ActiveWorkspaceSource(BoundWorkspaceSource, declared_name=None):
    """A bound workspace source currently selected in the workspace."""

    def current(self, view):
        return self.matches(view)

    def publication(self, sessions: WorkspaceSessions) -> VisiblePublication:
        """The selected view, while the workspace still holds it."""
        if self.identity in sessions.views:
            return ShownPublication(sessions.views[self.identity])
        return VisiblePublication()


class LoadingWorkspaceSource(ActiveWorkspaceSource):
    pass


class ShownWorkspaceSource(ActiveWorkspaceSource):
    def shown(self, view):
        return self.matches(view)

    async def park_for_switch(self):
        """Park the shown tab for a warm switch without full teardown.

        The transcript and binding stay live.  The full retire() is still
        used by eviction and lifecycle tests.
        """
        await self.view.app.workspace_chrome.native.park(self.view)
        return WarmParkedSource(self.view)


class WarmParkedSource(BoundWorkspaceSource):
    """A tab whose transcript and binding are still live after a warm switch."""

    async def park_for_switch(self):
        """Already parked warm — nothing to tear down."""
        return self


class ParkedWorkspaceSource(BoundWorkspaceSource):
    """A tab that was fully retired — needs full restore on next visit."""

    async def retire(self):
        return self


class SessionStartFailed(RuntimeError):
    """A session's own startup failed; the app has already shown that error."""


class ObservedWireRoot(ABC):
    """Currently observed bus wire root path, or absence when detached."""

    @abstractmethod
    def target_for(self, owner: ShownPublication) -> NavigationTarget:
        ...

    @classmethod
    def from_optional(cls, value: Path | None) -> ObservedWireRoot:
        return AbsentObservedWireRoot() if value is None else HeldObservedWireRoot(value)


@dataclass(frozen=True)
class AbsentObservedWireRoot(ObservedWireRoot):
    """Absent `ObservedWireRoot` carrying no value."""

    def target_for(self, owner: ShownPublication) -> NavigationTarget:
        return NoTarget()


@dataclass(frozen=True)
class HeldObservedWireRoot(ObservedWireRoot):
    """Held `ObservedWireRoot` carrying its present value."""

    value: Path

    def target_for(self, owner: ShownPublication) -> NavigationTarget:
        return owner.view.navigation_target if owner.view.belongs_to_wire(self.value) else NoTarget()


@dataclass(frozen=True)
class VisiblePublication:
    """What the workspace publishes when its source changes: this base publishes no view, so
    no root has a target in it. `ShownPublication` is the member that holds the selected view."""

    def target_for(self, root: ObservedWireRoot) -> NavigationTarget:
        return NoTarget()


@dataclass(frozen=True)
class ShownPublication(VisiblePublication):
    """The selected view, published. The view owns its target and its root applicability; the
    target is derived live from it on read, never cached."""

    view: SessionScope

    def target_for(self, root: ObservedWireRoot) -> NavigationTarget:
        return root.target_for(self)


class WorkspaceHost(CommsHost[Observing], NavigationHost):
    """What workspace sessions work through: an App (whose own _init_mode they call) that
    also provides these members. ToadApp inherits it, so this module never imports the app."""

    workspace_screen: WorkspaceScreen
    workspace_chrome: WorkspaceChrome
    session_navigation: SessionNavigation


class WorkspaceSessions(WorkspaceViews):
    def __init__(self, app: WorkspaceHost) -> None:
        self.app = app
        # Views the workspace always has; they are not tabs and never close.
        self.resident: dict[str, Callable[[SessionNavigation], SessionScope]] = {
            WELCOME: lambda sessions: WelcomeScreen()
        }
        self.views: dict[str, SessionScope] = {}
        self.source: WorkspaceSource = DetachedWorkspaceSource()

    def has_origin(self, identity: str) -> bool:
        return super().has_origin(identity) or identity in self.resident

    async def prepare(self, identity: str) -> SessionScope:
        if view := self.views.get(identity):
            return view
        await self.app._init_mode("workspace")
        sessions = self.app.session_navigation
        view = (sessions.get(identity) or self.resident[identity])(sessions)
        view.id = identity
        view.display = False
        self.views[identity] = view
        host = self.app.workspace_screen.query_one(SessionHost)
        await host.mount(view)
        if identity not in self.views:
            raise SessionStartFailed(identity)
        return view

    async def select(self, identity: str) -> SessionScope:
        destination = await self.prepare(identity)
        if self.source.shown(destination):
            return destination
        departing = self.source
        self.source = await departing.park_for_switch()
        # The preceding frame certifies the departing source. Revoke it before
        # LoadingWorkspaceSource admits any destination preparation callbacks.
        self.app.workspace_screen.frame_presentation.begin()
        self.source = LoadingWorkspaceSource(destination)
        # The arriving tree must participate in layout before its saved rows
        # can be prepared. Frames remain held by the navigation owner.
        departing.hide()
        destination.display = True
        await self.app.workspace_chrome.select(destination)
        await destination.prepare_presentation()
        destination.activate_session()
        if destination.AUTO_FOCUS:
            if target := destination.query_one_optional(destination.AUTO_FOCUS):
                target.focus(scroll_visible=False)
        self.source = ShownWorkspaceSource(destination)
        return destination

    async def retire(self) -> None:
        self.source = await self.source.retire()

    @property
    def source(self) -> WorkspaceSource:
        return self._source

    @source.setter
    def source(self, source: WorkspaceSource) -> None:
        """Every change to the selected source passes here: the selected view is published, and
        consumers derive its target from it on read."""
        self._source = source
        self._publication = source.publication(self)

    def navigation_owner(self) -> NavigationOwner:
        """Derived from the selected view, so a closed or non-navigating view never answers."""
        return self.source.navigation_owner(self)

    def owns(self, view: SessionScope) -> bool:
        return self.source.current(view)

    def visible_target(self, root: Path | None) -> NavigationTarget:
        """The selected logical destination, including while a modal covers its frame."""
        return self._publication.target_for(ObservedWireRoot.from_optional(root))

    def target_for_mode(self, identity: str, root: Path | None) -> NavigationTarget:
        """Resolve a transition's destination from its original workspace view."""
        view = self.views.get(identity)
        return (
            view.navigation_target
            if root is not None and view is not None and view.belongs_to_wire(root)
            else NoTarget()
        )

    def release_frame_callback(self, owner, callback) -> bool:
        """Admit mounted work through its original logical source binding.

        Hidden session mounts retain their same frame callback; workspace
        chrome has no session binding. The frame still owns widget attachment
        and terminal writes; the owner's message pump executes source I/O.
        """
        for view in owner.walk_ancestors(with_self=True):
            if isinstance(view, SessionScope):
                if not self.owns(view):
                    return False
                break
        owner.call_later(callback)
        return True

    def view_detached(self, view: SessionScope) -> None:
        if self.source.matches(view):
            self.source = DetachedWorkspaceSource()

    async def close(self, identity: str) -> None:
        if view := self.detach(identity):
            await self.finish(view)

    async def finish(self, view: SessionScope) -> None:
        self.composer_pool.release_matching(
            lambda host: view in host.ancestors_with_self, keep_draft=False
        )
        await view.close_presentation()
        await view.remove()

    async def aclose(self) -> None:
        """Finalize owned sources while their frame and operational bindings exist."""
        self.composer_pool.discard_all()
        await self.app.workspace_chrome.native.close()
        for view in tuple(self.views.values()):
            await view.close_presentation()
        self.source = DetachedWorkspaceSource()


class WorkspaceSessionShutdown:
    """Close session resources before Textual removes their message pumps."""

    async def _close_all(self) -> None:
        await self.workspace_sessions.aclose()
        await super()._close_all()
