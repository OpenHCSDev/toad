"""The configuration state owned by an application or one viewed object."""
from abc import abstractmethod
from objectstate import ObjectState
from textual.dom import DOMNode

from toad.client.view_settings import SettingsReading, ViewSettingsOwner


class SettingsReader(SettingsReading, DOMNode):
    @property
    def configuration_scope(self) -> SettingsScope:
        return next((node for node in self.walk_ancestors(with_self=True)
                     if isinstance(node, SettingsScope)), self.app)


class SettingsScope(SettingsReader):
    @property
    @abstractmethod
    def configuration_state(self) -> ObjectState: ...

    def settings_widgets(self, widget_type):
        return self.walk_children(widget_type)


class ViewSettingsScope(ViewSettingsOwner, SettingsScope):
    """A file, thread or channel reads its scope's settings."""

    def session_settings_entries(self, contents) -> tuple:
        """A view lists no agent session settings unless it is bound to a session's sources
        (`BoundSources`, ahead of this class in an agent view's MRO), as `SessionScope`."""
        return ()

    async def configuration_action_declarations(self):
        """A scope without backend configuration supplies no operation declarations."""
        return ()
