"""The original backend operation form for a native sidebar."""

from toad.client.sidebar_panels import ActionPropertiesPanel
from toad.widgets.sidebar_panel import SidebarPanelWidget
from toad.native_style import AutoHeight
from toad.widgets.comms_command_dialog import CommandForm


class ActionProperties(ActionPropertiesPanel, AutoHeight, CommandForm, SidebarPanelWidget):
    """The original backend operation form, using its original target writer."""

    def __init__(self, context, definition, fields):
        self.context = context
        super().__init__(definition, context.title, fields, context.observed.core)

    def request_configuration_refresh(self) -> None:
        self.post_message(self.ConfigurationRefreshRequested())
