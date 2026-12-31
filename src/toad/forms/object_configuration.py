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
from toad.comms_host import CommsHost
from toad.client.settings_panel import SettingsPanel
from toad.forms.editors import SelectEditor
from toad.forms.form_view import (
    FieldHelp,
    FieldView,
    GroupTitle,
    InlineFormView,
    ValueView,
)
from toad.setting_choices import SchemeName
from toad.widgets.acting_button import ActingButton
from toad.sourced_state import ObjectSettingField
from objectstate import ObjectState
from ui_theme.scheme import BackgroundColour
from textual.css._style_properties import Edges
from textual.view import FocusWithinView
from ui_theme.scheme import ForegroundColour
from toad.form_family import GroupFields
from ui_theme.scheme import SecondaryColour
from textual.geometry import Spacing
from typing import ClassVar
from formbridge.utils.styling_utils import RESET_BUTTON_SYMBOL
from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.registry.thread_model import ThreadModel
from toad.forms.editors import LineEditor



class ThreadModelEditor(LineEditor, shows=(ThreadModel,)):
    """A ThreadModel edited by its declared wire spelling."""
    accepts = "text"

    def value_text(self, value: object) -> str:
        encoded = FieldCodec.encode(value, ThreadModel)
        return "" if encoded is None else str(encoded)

    def read(self, text: str) -> object:
        stripped = text.strip()
        return FieldCodec.decode(ThreadModel, stripped or None)

class SchemeEditor(SelectEditor, ToadNode, shows=(SchemeName,)):
    """A colour scheme's name, picked from the schemes the running app has (pywal's included)."""

    def scheme_names(self) -> Iterable[str]:
        return self.app.colours.schemes


    def options(self) -> Iterable[tuple[str, object]]:
        return ((name, name) for name in self.scheme_names())


class ObjectFieldView(FieldView):
    @classmethod
    def family(cls):
        return ObjectFieldView

    field_type = ObjectSettingField

    @classmethod
    def field_for(cls, state: ObjectState, path) -> DeclaredField:
        return state.field(path.value)

    @classmethod
    def admits(cls, field: DeclaredField) -> bool:
        return super().admits(field) and field.allows_override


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
        super().__init__(ObjectValueView.reset_label, compact=True)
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


class ObjectValueView(ValueView, ObjectFieldView, shows=(ParameterInfo,)):
    reset_label: ClassVar[str] = RESET_BUTTON_SYMBOL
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

    def reset_field(self) -> None:
        super().reset_field()
        self.editor.paint_value()

    def mark(self, changed):
        overridden = self.overridden()
        super().mark(self.field.marked(changed))
        if self.editor.is_mounted:
            self.editor.paint_value()
        self.title.tooltip = self.source_text() if overridden else f"{self.source_text()} ({self.source_detail()})"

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


class ObjectGroupView(
    GroupFields,
    FocusWithinView,
    ObjectFieldView,
    ToadNode,
    shows=(DirectDataclassInfo,),
):
    app: CommsHost
    field_family = ObjectFieldView

    def __init__(
        self,
        field: DeclaredField,
        *,
        on_reset: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(field)
        self.build_parts()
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

    padding = Spacing(0, 1, 0, 1)

    @property
    def border(self) -> Edges:
        colours = self.app.colours
        colour = (colours.colour(SecondaryColour) if self.has_focus_within else
                  colours.mixed(BackgroundColour, SecondaryColour, 0.3) if colours.scheme.dark else
                  colours.colour(ForegroundColour).multiply_alpha(0.2))
        return Edges(*(("tall", colour),) * 4)


class SectionFormView(InlineFormView):
    """One section's form on the Settings page: as tall as its fields, the page scrolls."""

    field_family = ObjectFieldView
