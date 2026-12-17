"""Searchable, recently-used-first model picker for ACP sessions."""

from __future__ import annotations


from textual import events, work
from textual.app import ComposeResult
from textual.widgets import Static

from toad.client.model_picker_core import ModelChoice
from toad.client.session_settings import AdvertisedSetting, SessionSettingsPanel
from toad.acp.agent_configuration import (
    AdvertisedChoices,
    ModelConfigurationSetting,
)
from toad.core import input_events
from toad.core_event_carrier import CoreEventReceiver
from toad.forms.editors import ValueEditor
from toad.forms.form_view import FormViewport, InlineFormView
from toad.native_style import (
    HiddenOverflow,
    ScreenOverlay,
)
from toad.widgets.comms_command_dialog import CommandButtons, DismissCommandButton
from toad.widgets.model_selection import (
    ModelSelection,
    SelectionBounds,
)
from toad.widgets.prompt_popup import PromptPopup
from toad.widgets.prompt_popup import AlwaysOpenPromptPopup


class SessionModelEditor(
    ValueEditor,
    ModelSelection,
    shows=(ModelConfigurationSetting,),
):
    """The ordinary form owns the value; model search is its specialized editor."""

    @property
    def history_scope(self) -> str:
        return self.query_ancestor(SessionForm).prompt.model_history_scope

    def bind_control(self) -> None:
        self.listen(events.Mount, self.opened)

    def opened(self, event: events.Mount) -> None:
        self.query_ancestor(SessionForm).open_model(self)

    def model_setting(self) -> ModelConfigurationSetting:
        return self.field.metadata(AdvertisedChoices).setting

    @property
    def choices(self) -> tuple[ModelChoice, ...]:
        return self.model_setting().choices

    @property
    def current(self):
        return self.field.value

    def select_model(self, model_id: str) -> None:
        self.send(model_id)

    def paint(self) -> None:
        self.configuration_changed()

    def connect_provider(self) -> None:
        self.query_ancestor(SessionForm).publish_core(input_events.ProviderLogin())

    def dismiss_control(self) -> None:
        self.query_ancestor(SessionForm).dismiss_control()


class SessionForm(CoreEventReceiver, InlineFormView):

    def __init__(self, state, parts, prompt):
        super().__init__(state, parts)
        self.prompt = prompt

    def compose(self) -> ComposeResult:
        if not self.values:
            yield Static(SessionSettingsPanel.empty_text, markup=False)

    @classmethod
    def for_prompt(cls, prompt):
        state = prompt.agent_binding.configuration.editing()
        return cls(state, cls.field_family.of(state), prompt)

    def open_model(self, editor):
        """An inline form paints its model choices without taking keyboard focus."""
        editor.configuration_changed()

    def dismiss_control(self):
        """An inline selection leaves its form open."""

    def represents(self, configuration) -> bool:
        return tuple(row.field.metadata(AdvertisedSetting).setting
                     for row in self.values.values()) == configuration.picker_settings

    def values_changed(self, paths: set[str]) -> None:
        super().values_changed(paths)
        for event in SessionSettingsPanel.selections(self.state, paths & self.values.keys()):
            self.publish_core(event)


class PopupSessionForm(SessionForm):
    """Opening and dismissing a field acts on the containing popup."""

    def open_model(self, editor):
        if self.query_ancestor(ModelSwitcher).is_open:
            editor.focus_content(False)

    def dismiss_control(self):
        self.query_ancestor(ModelSwitcher).dismiss_control()


class FinishSessionSettings(DismissCommandButton):
    """Close the panel after its live settings have been chosen."""


class ModelSwitcher(
    AlwaysOpenPromptPopup,
    SelectionBounds,
    HiddenOverflow,
    ScreenOverlay,
    PromptPopup,
):
    """Every advertised session field, edited through the shared form machinery."""

    def compose_content(self) -> ComposeResult:
        self.form = PopupSessionForm.for_prompt(self.prompt)
        with FormViewport():
            yield self.form
        with CommandButtons():
            yield FinishSessionSettings("Done", variant="primary")

    def configuration_changed(self) -> None:
        if self.is_mounted and self.is_open:
            self.rebuild_form()

    @work(exclusive=True, group="session-form")
    async def rebuild_form(self) -> None:
        await self.recompose()
        if self.is_open:
            self.focus_content(False)

    def focus_content(self, scroll_visible: bool) -> None:
        if not self.form.represents(self.prompt.agent_binding.configuration):
            self.rebuild_form()
            return
        editor = next(iter(self.form.values.values()), None)
        if editor is None:
            self.query_one(FinishSessionSettings).focus()
            return
        editor.editor.focus()
        for model in self.query(SessionModelEditor):
            model.focus_content(False)
