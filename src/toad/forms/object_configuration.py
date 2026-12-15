"""The same declared form in an object's sidebar and its context editor."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from formbridge.forms.declared_fields import DeclaredField
from formbridge.forms.parameter_info_types import DirectDataclassInfo, ParameterInfo
from formbridge.utils.styling_utils import RESET_BUTTON_TOOLTIP
from textual import containers, events
from textual.app import ComposeResult
from textual.content import Content
from textual.view import AUTO, FILL, WidgetView
from toad.app_node import ToadNode
from toad.client.settings_panel import SettingsPanel
from toad.form_family import (
    ObjectFieldViews,
    ObjectValueFields,
)
from toad.forms.editors import SelectEditor
from toad.forms.form_view import (
    FieldHelp,
    FieldView,
    FormView,
    GroupTitle,
    GroupView,
    InlineFormView,
    ValueView,
)
import toad.forms.thread_model_editor as _thread_model_registration  # noqa: F401
from toad.setting_choices import SchemeName
from toad.widgets.acting_button import ActingButton
from formbridge.forms.value_editing import SelectEditing


class SchemeEditor(SelectEditing, SelectEditor, ToadNode, shows=(SchemeName,)):
    """A colour scheme's name, picked from the schemes the running app has (pywal's included)."""

    def scheme_names(self) -> Iterable[str]:
        return self.app.colours.schemes


    def options(self) -> Iterable[tuple[str, object]]:
        return ((name, name) for name in self.scheme_names())


class ObjectFieldView(ObjectFieldViews, FieldView):
    @classmethod
    def family(cls):
        return ObjectFieldView


class ResetSettingButton(ActingButton):
    """Compact inline reset button; resets using the parameter's own signature."""

    DEFAULT_CSS = """
    ResetSettingButton {
        min-width: 5;
        width: auto;
        margin-left: 1;
    }
    """

    def __init__(self):
        super().__init__(ObjectValueFields.reset_label, compact=True)
        self.tooltip = RESET_BUTTON_TOOLTIP

    async def act(self):
        self.query_ancestor(ObjectValueView).reset_field()


class ResetAllButton(ActingButton):
    """Header button resetting every setting in a section or Core agent group."""

    DEFAULT_CSS = """
    ResetAllButton {
        min-width: 11;
        width: auto;
        margin-left: 1;
    }
    """

    def __init__(self, label: str, on_reset: Callable[[], None]) -> None:
        super().__init__(SettingsPanel.reset_all_label, compact=True)
        self.tooltip = SettingsPanel.reset_all_tooltip(label)
        self._on_reset = on_reset

    async def act(self) -> None:
        self._on_reset()


class FieldControls(WidgetView, containers.Grid):
    """The editor fills the space left beside its reset control."""

    grid_size_columns = 2
    grid_columns = (FILL, AUTO)


class ObjectValueView(ObjectValueFields, ValueView, ObjectFieldView, shows=(ParameterInfo,)):
    def __init__(self, field):
        super().__init__(field)
        self.reset = ResetSettingButton()
        self.listen(events.Mount, lambda event: self.mark(False))

    def compose(self):
        yield self.title
        yield FieldHelp(self.description())
        with FieldControls():
            yield self.editor
            yield self.reset
        yield self.refusal

    def mark(self, changed):
        overridden = self.overridden()
        super().mark(self.field.marked(changed))
        if self.editor.is_mounted:
            self.editor.paint_value()
        self.title.tooltip = self.source_text() if overridden else f"{self.source_text()} ({self.source_detail()})"


class ObjectGroupView(GroupView, ObjectFieldView, shows=(DirectDataclassInfo,)):
    field_family = ObjectFieldView

    def __init__(
        self,
        field: DeclaredField,
        *,
        on_reset: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(field)
        self._on_reset = on_reset

    def compose(self) -> ComposeResult:
        if self._on_reset is None:
            yield GroupTitle(self.field.label)
        else:
            with containers.HorizontalGroup():
                yield GroupTitle(self.field.label)
                yield ResetAllButton(self.field.label, self._on_reset)
        yield FieldHelp(Content.from_markup(self.field.help))
        yield from self.parts


class ObjectFormView(FormView):
    field_family = ObjectFieldView


class SectionFormView(InlineFormView, ObjectFormView):
    """One section's form on the Settings page: as tall as its fields, the page scrolls."""
