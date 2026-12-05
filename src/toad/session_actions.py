"""Navigation effects shared by every tab that has an existing session identity."""
from __future__ import annotations



from formbridge.key_declarations import TextEntryMode
from toad.screens.session_view import SessionView
from toad.widget_actions import WidgetAction


class SessionViewAction(WidgetAction, affix="Action"):
    def available(self, context: SessionView) -> bool:
        return context.is_current


class ReturnToViewAction(SessionViewAction):
    """Return to the previously selected tab without closing this one."""
    title = "Previous tab"
    keys = {TextEntryMode: ("escape",)}
    show = True

    async def apply(self, context: SessionView) -> None:
        await context.app.session_navigation.return_from(context.app.workspace_sessions.source.identity)
