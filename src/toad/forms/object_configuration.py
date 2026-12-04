"""The same declared form in an object's sidebar and its context editor."""
from formbridge.forms.parameter_info_types import DirectDataclassInfo, ParameterInfo
from formbridge.utils.styling_utils import RESET_BUTTON_TOOLTIP
from textual import containers, events
from textual.view import AUTO
from toad.form_family import ObjectFieldViews, ObjectValueFields
from toad.forms.form_view import FieldHelp, FieldView, ValueView, GroupView, FormView
from toad.widgets.acting_button import ActingButton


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


class ObjectValueView(ObjectValueFields, ValueView, ObjectFieldView, shows=(ParameterInfo,)):
    def __init__(self, field):
        super().__init__(field)
        self.reset = ResetSettingButton()
        self.listen(events.Mount, lambda event: self.mark(False))

    def compose(self):
        yield self.title
        yield FieldHelp(self.description())
        with containers.HorizontalGroup():
            yield self.editor
            yield self.reset
        yield self.refusal

    def mark(self, changed):
        overridden = self.overridden()
        super().mark(overridden)
        if self.editor.is_mounted:
            self.editor.paint_value()
        self.reset.display = overridden
        self.title.tooltip = self.source_text() if overridden else f"{self.source_text()} ({self.source_detail()})"


class ObjectGroupView(GroupView, ObjectFieldView, shows=(DirectDataclassInfo,)):
    field_family = ObjectFieldView


class ObjectFormView(FormView):
    field_family = ObjectFieldView


class SectionFormView(ObjectFormView):
    """One section's form on the Settings page: as tall as its fields, the page scrolls."""

    height = AUTO
    overflow_y = "hidden"
