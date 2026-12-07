"""The bound agent session's advertised settings (model, thinking level, mode, and whatever
else the agent offers) as a settings-pane page. Textual's `AgentProperties` and Qt's
`QtSessionProperties` both inherit `SessionSettingsPanel`: the form's state, the event a
changed field sends the agent, and the page's name live here; each frontend draws the form."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import ClassVar

from formbridge.forms.declared_fields import DeclaredField
from metaclass_registry import AbstractHooksMeta
from objectstate import ObjectState

from toad.client.sidebar_panels import PanelSpec
from toad.core.events import CoreEvent


@dataclass(frozen=True)
class AdvertisedSetting:
    """The original advertised setting behind a projected form field."""

    setting: object


class SessionSettingsPanel(metaclass=AbstractHooksMeta):
    """The settings the session's agent advertised, each written back through the agent's own
    selection event, never through a copy of the setting."""

    panel_spec: ClassVar[PanelSpec] = PanelSpec(title="Session settings", flex=True, id="agent-settings")
    panel_identity: ClassVar[object] = "agent-settings"
    empty_text: ClassVar[str] = "This session has not advertised any settings."

    @staticmethod
    def session_state(configuration) -> ObjectState:
        """An editable projection of what the agent advertised, one field per setting."""
        return configuration.editing_settings(configuration.picker_settings)

    @staticmethod
    def selections(state: ObjectState, paths: Iterable[str]) -> Iterator[CoreEvent]:
        """The agent's own selection event for each changed field whose value differs from
        what the agent last advertised."""
        for path in sorted(paths):
            field = DeclaredField(state, state.parameter_structure.path(path))
            setting = field.metadata(AdvertisedSetting).setting
            if field.value != setting.current:
                yield setting.selection_event(field.value)
