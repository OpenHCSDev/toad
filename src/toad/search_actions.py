"""What a sidebar's search field does on a key, on Textual and Qt alike."""
from __future__ import annotations

from formbridge.key_declarations import TextEntryMode

from toad.client.sidebar_filter import SidebarSearchField
from toad.widget_actions import WidgetAction


class ClearSidebarSearchAction(WidgetAction):
    """Clear the sidebar search text."""
    keys = {TextEntryMode: ("escape",)}

    def available(self, context: SidebarSearchField) -> bool:
        return bool(context.search_text)

    def apply(self, context: SidebarSearchField) -> None:
        context.restart_search()
