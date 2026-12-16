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
