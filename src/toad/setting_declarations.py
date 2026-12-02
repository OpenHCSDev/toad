"""Pure choice and change-effect declarations shared by settings and renderers."""

from __future__ import annotations

from annotationlib import Format, get_annotations
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, ClassVar, cast

from agent_comms.nominal.declared_choice import DeclaredChoice
from objectstate.lazy_factory import LazyResolutionDataclass
from python_introspect import AnnotatedDataclassValidationMixin, AnnotationChoices

from formbridge.forms.declared_fields import DeclaredField

if TYPE_CHECKING:
    from toad.app import ToadApp


class SettingsScopeOwner:
    """Identity of a view that may override settings. The runtime methods live in
    ``toad.client.view_settings``; this class and its members are the identities
    that setting declarations name in ``scopes=(...)``, importing nothing from the
    client package."""


class ConversationScopeOwner(SettingsScopeOwner):
    """A thread or channel additionally owns conversation and composer settings."""


class SettingsDeclaration(AnnotatedDataclassValidationMixin, LazyResolutionDataclass):
    """An actual settings record and the scopes its own field declarations admit."""

    configuration_scopes: ClassVar[tuple[type[SettingsScopeOwner], ...]] = ()

    def __init_subclass__(cls, *, scopes: tuple[type[SettingsScopeOwner], ...] = (), **kwargs):
        super().__init_subclass__(**kwargs)
        cls.configuration_scopes = scopes

    @classmethod
    def field_source(cls, name: str) -> type[SettingsDeclaration]:
        return next(owner for owner in cls.__mro__
                    if name in get_annotations(owner, format=Format.STRING))

    @classmethod
    def admits_field(cls, name: str, scope: SettingsScopeOwner) -> bool:
        return any(isinstance(scope, admitted)
                   for admitted in cls.field_source(name).configuration_scopes)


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
    apply: Callable[[ToadApp, DeclaredField], None]

    def batch_key(self, field: DeclaredField) -> object:
        """Coalescing key when several fields are applied together (`apply_all`, multi-field saves).
        App-wide effects run once per batch; a `PerFieldEffect` keys on `(self, field.path)`."""
        return self

    @staticmethod
    def open_widgets(app, widget_type):
        return app.settings_widgets(widget_type)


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
    the runtime preferences module. ObjectConfiguration builds instances of it."""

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
