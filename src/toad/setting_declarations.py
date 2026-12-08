"""Pure choice and change-effect declarations shared by settings and renderers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from annotationlib import Format, get_annotations
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar, cast

from agent_comms.nominal.declared_choice import DeclaredChoice
from metaclass_registry import AbstractHooksMeta
from agent_comms.registry.agent_settings_wire import AgentSettingsScope
from objectstate.lazy_factory import LazyResolutionDataclass
from python_introspect import AnnotatedDataclassValidationMixin, AnnotationChoices

from formbridge.forms.declared_fields import DeclaredField
from formbridge.forms.parameter_form_service import ParameterFormService
from objectstate import is_ui_hidden_config_type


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
    def shown(self) -> bool:
        """Whether this part holds anything to show; a section with none is left out."""

    @abstractmethod
    def draw(self, page: SectionDrawing) -> None:
        """Draw this part through the frontend's ``page``."""

    @abstractmethod
    def reset(self, page: SectionDrawing) -> None:
        """Reset every admitted parameter owned by this part through ``page``."""

    @abstractmethod
    def matches(self, page: SectionDrawing, term: str) -> bool:
        """Whether any field owned by this part matches lowercase search ``term``."""


@dataclass(frozen=True)
class TreePart(SectionPart):
    """A group of the settings tree at the page's scope, as one introspected form."""

    field: DeclaredField

    def shown(self) -> bool:
        """A group the forms hide (`mark_ui_hidden_config`), or one with no field admitted
        by this scope, holds nothing."""
        return (not is_ui_hidden_config_type(self.field.annotation)
                and any(self.field.state.admits(path.value)
                        for path, _shown in ParameterFormService().parameters_for_state(
                            self.field.state, self.field.path.value)))

    def draw(self, page: SectionDrawing) -> None:
        page.draw_tree_part(self.field)

    def reset(self, page: SectionDrawing) -> None:
        page.reset_tree_field(self.field)

    def matches(self, page: SectionDrawing, term: str) -> bool:
        return page.tree_field_matches(self.field, term)


class AgentPart(SectionPart):
    """Core's agent settings at the page's scope: the layer Core owns for that scope."""

    def shown(self) -> bool:
        """Core's settings, or why they are not there yet: Core reads its rule gate at every
        scope, so the part always has something."""
        return True

    def draw(self, page: SectionDrawing) -> None:
        page.draw_agent_part()

    def reset(self, page: SectionDrawing) -> None:
        page.reset_agent_groups()

    def matches(self, page: SectionDrawing, term: str) -> bool:
        return page.agent_groups_match(term)


class SectionDrawing(metaclass=AbstractHooksMeta):
    """What a frontend draws a section's parts with: a plain parent, since each toolkit's
    widget has its own metaclass."""

    @abstractmethod
    def draw_tree_part(self, field: DeclaredField) -> None:
        """The form over ``field``'s group, its values worded by where each comes from."""

    @abstractmethod
    def draw_agent_part(self) -> None:
        """Core's agent settings for the page's scope, or why they are not there yet."""

    @abstractmethod
    def reset_tree_field(self, field: DeclaredField) -> None:
        """Reset every admitted parameter under ``field`` back to its inherited or default value."""

    @abstractmethod
    def reset_agent_groups(self) -> None:
        """Reset every Core agent setting group read at this scope."""

    @abstractmethod
    def tree_field_matches(self, field: DeclaredField, term: str) -> bool:
        """Whether any admitted leaf under ``field`` matches lowercase search ``term``."""

    @abstractmethod
    def agent_groups_match(self, term: str) -> bool:
        """Whether any Core agent setting group or leaf at this scope matches ``term``."""


class AgentLayerSection(SettingsDeclaration):
    """A group whose section also holds Core's agent settings for the same scope: the agent
    section is one section, Toad's agent display settings and then Core's own layer."""

    @classmethod
    def section_parts(cls, field: DeclaredField) -> tuple[SectionPart, ...]:
        return (*super().section_parts(field), AgentPart())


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

    def on_each_open(self, app: object, field: DeclaredField) -> None:
        for widget in self.open_widgets(app, self.owner):
            self.method(widget)
