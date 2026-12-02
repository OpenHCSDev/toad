"""Pure choice and change-effect declarations shared by settings and renderers."""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from annotationlib import Format, get_annotations
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar, cast

from agent_comms.nominal.declared_choice import DeclaredChoice
from metaclass_registry import AbstractHooksMeta
from agent_comms.registry.agent_settings_wire import AgentSettingsScope
from objectstate import ObjectState
from objectstate.lazy_factory import LazyResolutionDataclass
from python_introspect import AnnotatedDataclassValidationMixin, AnnotationChoices

from agent_comms.nominal.field_codec import FieldCodec
from formbridge.forms.declared_fields import DeclaredField
from formbridge.forms.placeholder_wording import PlaceholderWording
from objectstate import LazyDefaultPlaceholderService


class SettingsDeclaration(AnnotatedDataclassValidationMixin, LazyResolutionDataclass):
    """An actual settings record and the scopes its own field declarations admit: each is a
    class of Core's scope family (`AgentSettingsScope`), so a project, channel or thread may
    hold its own value for the field. A field whose class admits none is global only."""

    configuration_scopes: ClassVar[tuple[type[AgentSettingsScope], ...]] = ()

    def __init_subclass__(cls, *, scopes: tuple[type[AgentSettingsScope], ...] = (), **kwargs):
        super().__init_subclass__(**kwargs)
        cls.configuration_scopes = scopes

    @classmethod
    def field_source(cls, name: str) -> type[SettingsDeclaration]:
        return next(owner for owner in cls.__mro__
                    if name in get_annotations(owner, format=Format.STRING))

    @classmethod
    def admits_field(cls, name: str, scope: AgentSettingsScope) -> bool:
        return any(isinstance(scope, admitted)
                   for admitted in cls.field_source(name).configuration_scopes)

    @classmethod
    def section_parts(cls, field: DeclaredField) -> tuple[SectionPart, ...]:
        """What the Settings panel draws in this group's section: the group's own form."""
        return (TreePart(field),)


class SectionPart(ABC):
    """One form inside a section of the Settings panel; each frontend draws it."""

    @abstractmethod
    def draw(self, page: SectionDrawing) -> None:
        """Draw this part through the frontend's ``page``."""


@dataclass(frozen=True)
class TreePart(SectionPart):
    """A group of the settings tree at the page's scope, as one introspected form."""

    field: DeclaredField

    def draw(self, page: SectionDrawing) -> None:
        page.draw_tree_part(self.field)


class AgentPart(SectionPart):
    """Core's agent settings at the page's scope: the layer Core owns for that scope."""

    def draw(self, page: SectionDrawing) -> None:
        page.draw_agent_part()


class SectionDrawing(metaclass=AbstractHooksMeta):
    """What a frontend draws a section's parts with: a plain parent, since each toolkit's
    widget has its own metaclass."""

    @abstractmethod
    def draw_tree_part(self, field: DeclaredField) -> None:
        """The form over ``field``'s group, its values worded by where each comes from."""

    @abstractmethod
    def draw_agent_part(self) -> None:
        """Core's agent settings for the page's scope, or why they are not there yet."""


class AgentLayerSection(SettingsDeclaration):
    """A group whose section also holds Core's agent settings for the same scope: the agent
    section is one section, Toad's agent display settings and then Core's own layer."""

    @classmethod
    def section_parts(cls, field: DeclaredField) -> tuple[SectionPart, ...]:
        return (TreePart(field), AgentPart())


class SourcedState(ObjectState, ABC):
    """A settings state that says where each of its values comes from: a scope's settings over
    the scopes above it, or a scope of Core's agent settings over its ancestors."""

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


@dataclass(frozen=True)
class FamilyChoices[ChoiceT: DeclaredChoice](AnnotationChoices):
    family: type[ChoiceT]

    def choices(self) -> tuple[type[ChoiceT], ...]:
        return tuple(self.family.members_with(self.family))

    def label(self, choice: object) -> str:
        # AnnotationChoices erases the type at its UI boundary; choices() supplies
        # members of this declared nominal family.
        return cast(type[ChoiceT], choice).choice_label()


@dataclass(frozen=True)
class Effect:
    """What the app does when a setting changes. A view applies it to itself when the value
    its scope resolves changes; the global settings apply it to the app."""

    apply: Callable[[object, DeclaredField], None]

    def batch_key(self, field: DeclaredField) -> object:
        """Coalescing key when several fields are applied together (`apply_all`, multi-field saves).
        App-wide effects run once per batch; a `PerFieldEffect` keys on `(self, field.path)`."""
        return self

    @staticmethod
    def open_widgets(app, widget_type):
        return app.settings_widgets(widget_type)

    def apply_in_view(self, view: object, field: DeclaredField) -> None:
        """A change the view's scope resolved: the view's own widgets follow it."""
        self.apply(view, field)

    def apply_in_scope(self, field: DeclaredField, applied: Callable[[DeclaredField], None]) -> None:
        """A change a project, channel or thread layer holds: a view-wide effect waits for the
        views that resolve it. ``applied`` applies a field's effect to the app."""


class AppEffect(Effect):
    """An effect on the whole app, whichever scope's value changed: the views do not repeat it,
    and a scope with no view open still applies it."""

    def apply_in_view(self, view: object, field: DeclaredField) -> None:
        """The scope that changed already applied it to the app."""

    def apply_in_scope(self, field: DeclaredField, applied: Callable[[DeclaredField], None]) -> None:
        applied(field)


class PerFieldEffect(Effect):
    """An effect whose body inspects `field.path` and must run once per matching field in a batch."""

    def batch_key(self, field: DeclaredField) -> object:
        return (self, field.path)


class EachOpenWidget(Effect):
    """A widget capability's own method as a setting effect.

    The class the method is declared on is the widget type: a change runs the
    method on every open widget composing that capability.
    """

    owner: type

    def __init__(self, method: Callable[[object], None]) -> None:
        super().__init__(self.on_each_open)
        self.method = method

    def __set_name__(self, owner: type, name: str) -> None:
        self.owner = owner

    def on_each_open(self, app: ToadApp, field: DeclaredField) -> None:
        for widget in self.open_widgets(app, self.owner):
            self.method(widget)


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
    """A form over a `SourcedState`: each label names its value's source, and an unset field
    previews the value it inherits in Core's own spelling ("low", not the class)."""

    def text(self, state: SourcedState, path: str, value: object) -> str:
        encoded = None if value is None else FieldCodec.encode(value)
        if encoded is None:
            return LazyDefaultPlaceholderService._format_placeholder_text(None, "")
        return encoded if isinstance(encoded, str) else json.dumps(encoded)

    def source(self, state: SourcedState, path: str) -> str:
        return state.source_text(path)


def scope_label(scope_id: str | None) -> str:
    """The plain name of the scope a provenance answer names."""
    return AgentSettingsScope.parse(scope_id or "").label
