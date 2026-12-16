"""A form over an ObjectState, laid out the way formbridge reads its declarations."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterator

from formbridge.forms.declared_fields import DeclaredField
from formbridge.forms.parameter_info_types import ParameterInfo
from formbridge.forms.value_editing import ValueEditing
from objectstate import ObjectState
from rich.style import Style
from textual import containers, events, lazy, on
from textual.app import ComposeResult
from textual.content import Content
from textual.geometry import Spacing
from textual.layouts.stream import StreamLayout
from textual.view import (
    AUTO,
    WidgetView,
)
from ui_theme.scheme import (
    ErrorColour,
    MutedColour,
)

from toad.form_family import FieldForm, FieldViews, GroupFields
from toad.forms.editors import ValueEditor
from toad.forms.flash_surface import TextualFlashSurface
from toad.native_style import StaticView, VerticalWidgetView
from typing import ClassVar
from formbridge.forms.form_following import FollowedValueView


class FieldTitle(StaticView):
    padding = Spacing(0, 0, 0, 1)
    text_style = Style(bold=True)


class FieldHelp(StaticView):
    padding = Spacing(0, 0, 0, 1)
    margin = Spacing(0, 0, 1, 0)

    @property
    def paint_foreground(self):
        return self.app.colours.colour(MutedColour)


class FieldRefusal(FieldHelp):
    @property
    def paint_foreground(self):
        return self.app.colours.colour(ErrorColour)


class GroupTitle(StaticView):
    padding = Spacing(0, 0, 0, 1)

    @property
    def paint_foreground(self):
        return self.app.colours.colour(GroupFields.heading_colour)


class FieldView(FieldViews, VerticalWidgetView):
    """One parameter of a form, shown the way its formbridge kind asks for."""

    def __init__(self, field: DeclaredField) -> None:
        super().__init__()
        self.field = field

    @property
    def margin(self) -> Spacing:
        return Spacing(0, 0, 0 if self.last_child else 1, 0)

    @classmethod
    def family(cls):
        return FieldView

    def show_field(self, shown: bool) -> None:
        self.display = shown

    @abstractmethod
    def values(self) -> Iterator[ValueView]:
        """The views below this one that hold a single value."""


class ValueView(FollowedValueView, FieldView, shows=(ParameterInfo,)):
    """A field with one value: its label, its help and the editor for its kind."""

    CHANGED_MARK: ClassVar[str] = " ●"
    editor: ValueEditor

    def __init__(self, field: DeclaredField) -> None:
        super().__init__(field)
        self.editor = self.editor_for(ValueEditor)
        self.title = FieldTitle(field.label)
        self.refusal = FieldRefusal("", markup=False)
        self.refusal.display = False

    def compose(self) -> ComposeResult:
        yield self.title
        yield FieldHelp(self.description())
        yield self.editor
        yield self.refusal

    @on(ValueEditor.Feedback)
    def show_feedback(self, message: ValueEditor.Feedback) -> None:
        message.stop()
        self.refusal.update(message.text)
        self.refusal.display = bool(message.text)

    def description(self) -> Content:
        help = Content.from_markup(self.field.help)
        if accepts := self.accepts_text:
            help = Content.assemble(help, (f"\n{accepts}", "$text-secondary"))
        return Content.assemble(help, (self.editor.default_note(), "$text-secondary"))

    @property
    def refused(self) -> bool:
        """Whether this native editor is refusing what was typed."""
        return bool(self.editor.feedback)

    def mark(self, changed: bool) -> None:
        """Say on the title whether the value differs from the saved one."""
        self.title.update(Content.assemble(self.field.label, (self.changed_mark(changed), "$text-warning")))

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





class InlineFormView(FieldForm, WidgetView, containers.VerticalScroll):
    """An intrinsically sized form; its containing panel owns scrolling."""

    height = AUTO
    overflow_y = "hidden"

    field_family = FieldView

    parts: list[FieldView]

    DEFAULT_LAYOUT = StreamLayout

    def __init__(self, state: ObjectState, parts: list[FieldView]) -> None:
        super().__init__()
        self.state = state
        self.parts = parts
        self.build_index()
        self.flash_surface = TextualFlashSurface(self)
        self.flash_surface.bind_targets(self.values)
        self.listen(events.Mount, self._mount_follow)
        self.listen(events.Unmount, self._unmount_follow)

    def _mount_follow(self, event: events.Mount) -> None:
        lazy.Reveal.reveal(self, list(self.parts))
        self.follow_state()

    def _unmount_follow(self, event: events.Unmount) -> None:
        self.leave_state()

    def repaint_editor(self, editor: ValueEditing) -> None:
        ve: ValueEditor = editor  # type: ignore[assignment]
        if ve.is_mounted:
            ve.paint_value()
