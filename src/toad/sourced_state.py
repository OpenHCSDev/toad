"""A settings state that says where each value comes from, and the field forms show over it.

Light on purpose: the form family (`toad.form_family`) imports it, and the form package loads
without Qt or Core's registry.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from functools import cached_property
from typing import ClassVar

from agent_comms.nominal.field_codec import FieldCodec
from formbridge.forms.declared_fields import DeclaredField
from formbridge.forms.parameter_form_service import ParameterFormService
from formbridge.forms.placeholder_wording import PlaceholderWording
from objectstate import LazyDefaultPlaceholderService, ObjectState


class SourcedState(ObjectState, ABC):
    """A settings state that says where each of its values comes from: a scope's settings over
    the scopes above it, or a scope of Core's agent settings over its ancestors."""

    @property
    def visual_scope_id(self) -> str:
        """Scope identifier shown in visual headers and badges; defaults to `scope_id`."""
        return self.scope_id

    def field_is_modified(self, field: ObjectSettingField) -> bool:
        """Whether ``field`` differs from what this scope inherits."""
        return field.overridden

    def is_field_inherited(self, field: ObjectSettingField) -> bool:
        """Whether ``field`` is currently showing a parent scope's value."""
        return not field.overridden

    def can_reset_override(self, field: ObjectSettingField) -> bool:
        """Whether ``field`` holds a local scope override that can be reset."""
        return field.overridden

    def reset_all_tooltip(self) -> str:
        """Tooltip for resetting all sort order and filter toggles in this scope."""
        return "Reset sort order and filters to inherited defaults"

    @abstractmethod
    def source_text(self, path: str) -> str:
        """Where the value at ``path`` comes from, in the words the TUI's source line uses."""

    @abstractmethod
    def admits(self, path: str) -> bool:
        """Whether this state may hold its own value at ``path``."""

    @property
    @abstractmethod
    def defaults(self) -> ObjectState:
        """The global settings state, whose concrete declarations every layer's fields show."""

    def field(self, path: str) -> ObjectSettingField:
        return ObjectSettingField(self, self.parameter_structure.path(path))

    def is_field_marked(self, path: str, changed: bool) -> bool:
        """Whether the field at ``path`` shows its marker: overridden on scoped layers."""
        return self.field(path).overridden

    def excluded_fields(self, parent_path: str = "") -> list[str]:
        """Direct child field names of ``parent_path`` that this scope does not admit."""
        return [
            path.field_name
            for path, _parameter in ParameterFormService().parameters_for_state(self, parent_path)
            if not self.admits(path.value)
        ]


class WholeState(SourcedState):
    """A state whose own declarations are the ones its fields show, and which may hold every
    one of them: the global settings, and each scope of Core's agent settings."""

    def field_is_modified(self, field: ObjectSettingField) -> bool:
        return field.path.value in self.signature_diff_fields

    def is_field_inherited(self, field: ObjectSettingField) -> bool:
        return False

    def can_reset_override(self, field: ObjectSettingField) -> bool:
        return False

    def reset_all_tooltip(self) -> str:
        return "Reset sort order and filters to built-in defaults"

    @property
    def defaults(self) -> ObjectState:
        return self

    def admits(self, path: str) -> bool:
        return True

class ObjectSettingField(DeclaredField):
    """The original concrete declaration, over a lazy field's actual state.

    Lives on the light side so form_family can import it without pulling in
    the runtime preferences module. Every `SourcedState` builds instances of it."""

    @property
    def declaration(self):
        return self.state.defaults.parameter_structure.declarations[self.path.value]

    @property
    def owner_type(self):
        return DeclaredField(self.state.defaults, self.path).owner_type

    @property
    def allows_override(self) -> bool:
        return self.state.admits(self.path.value)

    @property
    def overridden(self) -> bool:
        return self.allows_override and self.state.parameters[self.path.value] is not None

    def marked(self, changed: bool) -> bool:
        return self.state.is_field_marked(self.path.value, changed)

    @cached_property
    def search_text(self) -> str:
        """What a search matches: concrete declared labels along the path plus the path itself."""
        labels = " ".join(
            self.state.field(step.value).label
            for step in self.state.parameter_structure.ancestors(self.path)
        )
        return f"{labels} {self.path.value}".lower()

    @property
    def source_text(self) -> str:
        return self.state.source_text(self.path.value)

    @property
    def source_detail(self) -> str:
        scope, owner = self.state.get_provenance(self.path.value)
        return f"{owner.__module__}.{owner.__qualname__} · {scope or 'global'}"

    def reset(self) -> None:
        """Back to the signature default; the state decides which scope that writes to."""
        self.state.reset_parameter(self.path.value)


class SourcedStateWording(PlaceholderWording):
    """A form over a `SourcedState`: unset fields preview inherited values visually in Core's
    spelling ("low", not the class), and provenance appears on hover tooltip instead of a
    repeated text row under every label."""

    def text(self, state: SourcedState, path: str, value: object) -> str:
        encoded = None if value is None else FieldCodec.encode(value, state.field(path).annotation)
        if encoded is None:
            return LazyDefaultPlaceholderService._format_placeholder_text(None, "")
        return encoded if isinstance(encoded, str) else json.dumps(encoded)

    def tooltip(self, state: SourcedState, path: str) -> str:
        return state.source_text(path)
