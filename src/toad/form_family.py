"""The form family both frontends inherit: which view shows a declared field, which editor
edits it, how a form splits into pages, searches and marks changes, and how an editor reads
its text back. Textual's `toad.forms` and Qt's `toad.qt.placement` add only native
widgets, painting and event wiring on top of these parents and formbridge's.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterator
from typing import ClassVar


from formbridge.forms.declared_fields import DeclaredField, DeclaredViews
from formbridge.forms.form_following import FollowedFieldView, FollowedValueView, FollowingForm
from formbridge.forms.parameter_form_service import ParameterFormService
from formbridge.forms.value_editing import ValueEditing
from formbridge.utils.styling_utils import RESET_BUTTON_SYMBOL
from objectstate import ObjectState
from ui_theme.scheme import PrimaryColour, ThemeColour

from toad.forms.flash_surface import TextualFlashSurface


# The editors.







# The field views.

class FieldViews(FollowedFieldView, DeclaredViews):
    """A family of views, each over one ObjectState field, chosen by formbridge's kind for it.

    Each frontend root names itself as `family()`; a sub-family (an object form's views)
    names itself, so one family's lookup never returns another's member.
    """

    field_type: ClassVar[type[DeclaredField]] = DeclaredField
    field: DeclaredField

    @classmethod
    @abstractmethod
    def family(cls) -> type[FieldViews]:
        """The root of the family this view belongs to."""

    @classmethod
    def members(cls):
        return (member for member in super().members() if member.family() is cls.family())

    @classmethod
    def admits(cls, field: DeclaredField) -> bool:
        return True

    @classmethod
    def of(cls, state: ObjectState, parent: str = "") -> list:
        """Show ObjectState's direct children; formbridge supplies each field's kind.

        ObjectState already extracted this topology. Reading it does not rebuild
        a second form tree or re-analyze the held object's values.
        """
        return [cls.part(shown) for shown in cls.shown(state, parent)]

    @classmethod
    def field_for(cls, state: ObjectState, path) -> DeclaredField:
        """Build this family's field wrapper for one path on ``state``."""
        return cls.field_type(state, path)

    @classmethod
    def shown(cls, state: ObjectState, parent: str = "") -> list[tuple]:
        """The direct children this family shows, as (parameter, field), with no view built:
        knowing which fields a form holds is cheap, and building their views is not."""
        return [(parameter, field)
                for path, parameter in ParameterFormService().parameters_for_state(state, parent)
                if cls.admits(field := cls.field_for(state, path))]

    @classmethod
    def part(cls, shown: tuple):
        """The view of one shown field."""
        parameter, field = shown
        return cls.showing(type(parameter).__mro__)(field)

    @abstractmethod
    def show_field(self, shown: bool) -> None:
        """Show or hide this view natively."""


class ValueFields(FollowedValueView, FieldViews):
    """A field with one value: its label, its help and the editor for its kind."""

    CHANGED_MARK: ClassVar[str] = " ●"

    def editor_for(self, editors: type[ValueEditing]) -> ValueEditing:
        """This field's editor from a frontend's editor family."""
        return editors.declared_for(self.field)

    @property
    def accepts_text(self) -> str:
        """The declared bounds as help: `accepts: >= 1`; empty when unbounded."""
        bounds = self.field.bounds_text
        return f"accepts: {bounds}" if bounds else ""

    def changed_mark(self, changed: bool) -> str:
        """What follows the label when the value differs from the saved one."""
        return self.CHANGED_MARK if changed else ""

    def filter(self, term: str) -> bool:
        shown = term in self.field.search_text
        self.show_field(shown)
        return shown




class ObjectValueFields(ValueFields):
    """One setting of a scoped configuration (`ObjectSettingField` or `AgentSettingField`):
    whether this scope overrides it, where its value comes from, and resetting it. Textual's
    object form and Qt's both inherit this; each draws visual placeholder semantics and an
    inline override-only Reset control."""

    reset_label: ClassVar[str] = RESET_BUTTON_SYMBOL

    def overridden(self) -> bool:
        """This scope holds its own value, where the setting admits one."""
        return self.field.overridden

    def source_text(self) -> str:
        return self.field.source_text

    def source_detail(self) -> str:
        """Which declaration and scope the shown value comes from."""
        return self.field.source_detail

    def reset_field(self) -> None:
        """Back to the parameter's own signature default, refusal cleared."""
        self.field.reset()
        self.editor.clear_feedback()


class GroupFields(FieldViews):
    """A nested dataclass: a heading and the views of its fields."""

    heading_colour: ClassVar[type[ThemeColour]] = PrimaryColour
    field_family: ClassVar[type[FieldViews]]
    parts: list

    def build_parts(self) -> None:
        self.parts = self.field_family.of(self.field.state, self.field.path.value)

    def values(self) -> Iterator[FollowedValueView]:
        for part in self.parts:
            yield from part.values()

    def filter(self, term: str) -> bool:
        shown = any([part.filter(term) for part in self.parts])
        self.show_field(shown)
        return shown


# The form.

class FieldForm(FollowingForm):
    """Every shown field of an ObjectState, on one form or split into its declared pages."""

    field_family: ClassVar[type[FieldViews]]
    flash_surface: TextualFlashSurface

    def values_changed(self, paths: set[str]) -> None:
        changed = paths & self.values.keys()
        for path in changed:
            self.repaint_editor(self.values[path].editor)
        if changed:
            self.flash_surface.queue_flash(changed)

    def leave_state(self) -> None:
        super().leave_state()
        self.flash_surface.dispose()

    @classmethod
    def whole(cls, state: ObjectState):
        """Every shown field of the state on one form."""
        return cls(state, cls.field_family.of(state))

    def filter(self, term: str) -> None:
        self.filter_parts(term)
