"""The Qt `Page` base: a page of the window shown when selected, read again when
Core's stores change.

Lives in its own module (rather than `toad.qt.window`) because `QtThreadView`
inherits it, and `toad.qt.acp_tab` inherits `QtThreadView`. If `Page` lived in
window.py, then `thread_view → window → acp_tab (via window.py's tail import) →
thread_view` would cycle — the partial module would raise on the inner
`from toad.qt.thread_view import QtThreadView`. Splitting `Page` out breaks the
chain so both views can inherit it without the cycle.
"""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from toad.client.application import ClientApplication
from toad.navigation_context import NavigationOwner, NoNavigationOwner


class Page:
    """A page of the window: shown when selected, read again when Core's stores change."""

    id: str

    @property
    def mode(self) -> str:
        return self.id

    def reload(self) -> None:
        """A page fed by its own subscription has nothing to read again."""

    def stores_observed(self, revision) -> None:
        """Core announced a store revision; reload unless this page knows it is unchanged."""
        self.reload()

    def workspace_navigation_owner(self, views) -> NavigationOwner:
        """What the workspace navigates through while this page is selected
        (`QtWorkspaceViews.navigation_owner`): nothing, for a page that does not navigate."""
        return NoNavigationOwner(views.app)

    def external_transcript_changed(self) -> None:
        """A page showing no thread's transcript has no CLI items to read."""

    def viewport_geometry_changed(self) -> None:
        """The enclosing window resized or its safe-area margins changed; pages without a
        composer have nothing to refit."""

    def toast_viewport(self):
        """The scrolling message viewport to centre `QtSwitchToast` over, or None."""
        return None

    def shown(self, window: ClientApplication) -> None:
        """Selected: read again."""
        self.reload()


class NonTranscriptPage(Page):
    """Pages whose shown hook marks no transcript active."""

    def shown(self, window: ClientApplication) -> None:
        ...


class QtNonTranscriptWidget(NonTranscriptPage, QWidget):
    """A `QWidget` hosting a `NonTranscriptPage` (`Welcome`, `QtOpeningSessionView`)."""
