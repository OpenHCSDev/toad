from __future__ import annotations

from abc import abstractmethod

from objectstate import ObjectState, ObjectStateRegistry

from toad.preferences import SavedSettings


class ApplicationSettings:
    """An application's own ToadSettings lifecycle, inherited by ClientApplication and ThemedApp."""

    _saved_settings: SavedSettings | None = None

    @property
    def saved_settings(self) -> SavedSettings:
        """The settings holder this launch reads and writes, opened lazily on first access."""
        if self._saved_settings is None:
            self._saved_settings = self.open_settings()
            ObjectStateRegistry.register(self._saved_settings.state)
        return self._saved_settings

    @saved_settings.setter
    def saved_settings(self, value: SavedSettings) -> None:
        if self._saved_settings is value:
            return
        self._saved_settings = value
        ObjectStateRegistry.register(value.state)

    @abstractmethod
    def open_settings(self) -> SavedSettings:
        """Build the initial SavedSettings for this application."""

    @property
    def settings(self):
        """The settings in use, to read from; `saved_settings` changes and saves them."""
        return self.saved_settings.current

    @property
    def configuration_state(self) -> ObjectState:
        """The ObjectState backing `settings`; SettingsReader widgets resolve to this."""
        return self.saved_settings.state

    @property
    def read_configuration_state(self) -> ObjectState:
        """Read-only configuration state for this application; identical to `configuration_state`."""
        return self.configuration_state
