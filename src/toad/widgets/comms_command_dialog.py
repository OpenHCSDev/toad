"""The shared form edits one backend-declared operation and its catalogs."""
from __future__ import annotations

from abc import abstractmethod

from agent_comms.cli_verbs.cli_command import TargetAction
from agent_comms.cli_verbs.target_fields import TargetField
from agent_comms.execution.config_options import ModelConfigOption
from agent_comms.transport.request import CoreAccess
from toad.native_style import AutoVertical, FillVerticalScroll
from toad.client.model_picker_core import (
    CatalogChoiceSelection,
    CatalogModelField,
)
from toad.screens.keymap import ThreeRowMaxHeight

from formbridge.key_declarations import TextEntryMode
from toad.client.command_draft import CommandFormCore, CommandText
from toad.client.host import CommandOrigin
from toad.client.model_selection import (
    ThreadModelChoiceView,
    ThreadModelPick,
    ThreadModelSelection,
    ThreadModelState,
)
from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.css.scalar import Scalar

from textual.events import Mount, Unmount
from textual.screen import Screen
from textual.widgets import Button, Static
from textual.widget import Widget

from textual.worker import Worker, WorkerFailed
from toad.forms.editors import ValueEditor
from toad.forms.form_view import InlineFormView
from toad.native_style import (
    AutoHeight,
    DockedBottom,
    EllipsisOverflow,
    FillWidth,
    SideMargin,
)
from toad.screens.modal import (
    DismissibleShadedScreen,
    ModalPanel,
    ModalScreen,
    ShadedScreen,
)
from toad.widget_actions import DismissibleControl, WidgetAction
from toad.widgets.acting_button import ConfirmButton, Confirms, DismissButton
from toad.widgets.checkbox import Checkbox
from toad.widgets.model_selection import ModelSelection
from toad.worker_group import WorkerGroup
from toad.widgets.provider_login import TextualProviderLoginPresentation
from toad.forms.editors import ChangedValueEditor
from toad.forms.presentation import FramedControl
from formbridge.forms.value_editing import MultilineEditing
from textual.geometry import Spacing
from textual.widgets import TextArea
from toad.tone_paint import UntintedTonePaint



class CommandTextEditor(
    MultilineEditing,
    ChangedValueEditor,
    UntintedTonePaint,
    FramedControl,
    TextArea,
    shows=(CommandText,),
):
    height = Scalar.from_number(5)

    padding = Spacing(0, 1, 0, 1)

    change_message = TextArea.Changed

    def control_arguments(self) -> dict[str, object]:
        return {"text": str(self.field.value or "")}

    def changed_value(self, message: TextArea.Changed) -> object:
        return self.text

    def paint(self) -> None:
        value = str(self.field.value or "")
        if self.text != value:
            with self.prevent(TextArea.Changed):
                self.load_text(value)


class CatalogField(CatalogModelField, ValueEditor, Button, shows=(ModelConfigOption,)):
    """The shared model selector edits the form's canonical draft value."""

    def bind_control(self):
        self.paint()

    def paint(self):
        self.label = self.catalog_label()

    @on(Button.Pressed)
    def on_button_pressed(self, event: Button.Pressed):
        event.stop()
        self.choose()

    @work(exclusive=True)
    async def choose(self):
        value = await self.app.push_screen_wait(CatalogChoiceDialog(self))
        if value is not None and self.is_attached:
            self.apply_catalog_choice(value)


class ModalModelSelection(ModelSelection):
    """Modal dialog model selection whose Escape dismisses the hosting screen."""

    def compose(self):
        yield from self.compose_content()

    @on(Mount)
    def on_mount(self):
        self.focus_content(False)

    def dismiss_control(self) -> None:
        self.screen.dismiss(None)


class CatalogFieldSelection(CatalogChoiceSelection, ModalModelSelection):
    def __init__(self, editor: CatalogField):
        self.editor = editor
        super().__init__()

    def select_model(self, model_id: str):
        self.screen.dismiss(model_id)

    @work(exclusive=True)
    async def connect_provider(self):
        await self.connect_catalog_provider()
        if self.is_attached:
            self.search_input.focus()


class CatalogChoiceDialog(ShadedScreen, ModalScreen[str]):
    def __init__(self, editor: CatalogField):
        super().__init__()
        self.editor = editor

    def compose(self):
        yield CatalogFieldSelection(self.editor)


class ThreadModelPicker(ThreadModelSelection, ModalModelSelection):
    """The thread tab's model picker on Textual, over Core's state for the thread: the same
    binding Qt's `QtThreadModelSelection` draws."""

    def __init__(self, model_state: ThreadModelState, history_scope: str):
        self.model_state = model_state
        super().__init__()
        self.history_scope = history_scope

    def choose_pick(self, pick: ThreadModelPick) -> None:
        self.screen.dismiss(pick)


class ThreadModelChoiceDialog(
    ThreadModelChoiceView, ShadedScreen, ModalScreen[ThreadModelPick]
):
    def __init__(self, model_state: ThreadModelState, history_scope: str):
        super().__init__()
        self.bind_thread_model_choice(model_state, history_scope)
        self.picker = ThreadModelPicker(model_state, history_scope)

    def compose(self):
        yield self.picker


class ViewAction(WidgetAction, affix="Action"):
    pass


class ApplyCommandAction(ViewAction):
    title = 'Apply'
    keys = {TextEntryMode: ('ctrl+enter',)}
    show = True

    async def apply(self, context: CommandForm) -> None:
        await context.confirm()


class CommandBox(ModalPanel):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = 68
        self.styles.max_width = "95%"
        self.styles.height = "90%"
        self.styles.padding = (1, 2)




class InlineCommandFormScroll(AutoHeight, FillVerticalScroll):
    """An embedded form takes its content height inside the existing panel."""


class CommandTitle(ThreeRowMaxHeight, EllipsisOverflow, Static):
    pass


class CommandButtons(DockedBottom, Horizontal):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.height = 3
        self.styles.align_horizontal = "center"


class InlineCommandButtons(AutoVertical):
    """An embedded form's actions stack within the available sidebar width."""


class CommandButton(FillWidth, SideMargin, Button):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.min_width = 0


class ApplyCommandButton(ConfirmButton, CommandButton):
    """Applies the confirmed command."""


class DismissCommandButton(DismissButton, CommandButton):
    """Command dialog dismiss button."""


class CancelCommandButton(DismissCommandButton):
    """Closes the dialog without applying."""


class CommandConfirmation(Static):
    """What applying the command will do."""


class CommandConfirmed(Checkbox):
    """The user's confirmation of that operation."""


class CommandPreparation(WorkerGroup):
    """One preparation follows the current draft without restarting on each edit."""


class CommandForm(TextualProviderLoginPresentation, CommandFormCore, Confirms, DismissibleControl, Vertical, actions=(ApplyCommandAction,)):
    """One backend operation, embedded in a panel or presented as a dialog."""

    scroll_type = InlineCommandFormScroll
    buttons_type: type[Widget] = CommandButtons

    def __init__(self, definition: TargetAction, target: str, fields: tuple[TargetField, ...],
                 core: CoreAccess):
        super().__init__()
        self.init_draft(definition, target, fields, core)
        self.form: InlineFormView = InlineFormView.whole(self.state)

    @property
    def provider_host(self):
        return self.app.coordination_access.connection



    def compose(self) -> ComposeResult:
        yield CommandTitle(f"{self.definition.label} — {self.target}", markup=False)
        with self.scroll_type():
            yield CommandConfirmation('', markup=False)
            yield self.form
            yield CommandConfirmed('I confirm this operation')
        with self.buttons_type():
            yield ApplyCommandButton('Apply', variant='primary')
            yield CancelCommandButton('Cancel')

    @abstractmethod
    async def handle_submission(self, arguments: dict[str, str | None]) -> None: ...

    def apply_enabled(self) -> bool:
        return not self.query_one(ApplyCommandButton).disabled

    def set_apply_enabled(self, enabled: bool) -> None:
        self.query_one(ApplyCommandButton).disabled = not enabled

    @on(Mount)
    def on_mount(self):
        self.open_draft()

    @on(Unmount)
    def on_unmount(self):
        self.close_draft()

    async def replace_draft_form(self) -> None:
        self.workers.cancel_group(self, CommandPreparation.group)
        self.workers.cancel_group(self, 'command-confirmation')
        self.form = InlineFormView.whole(self.state)
        await self.recompose()

    @on(Worker.StateChanged)
    async def preparation_changed(self, event: Worker.StateChanged) -> None:
        if (event.worker.node is self and event.worker.group == CommandPreparation.group
                and event.worker.is_finished and not event.worker.is_cancelled
                and self.draft_alive()):
            try:
                await event.worker.wait()
            except WorkerFailed as error:
                self.preparation_failed(error.error)
            else:
                self.preparation_completed()

    def repaint_choice(self, name):
        editor = self.form.values[name].editor
        editor.call_after_refresh(editor.paint_value)

    def draft_alive(self) -> bool:
        return self.is_attached and self.form.is_attached

    async def draft_run_thread(self, work):
        return await self.app.preparation.run_thread(work)

    def preparing(self) -> bool:
        return CommandPreparation.running_on(self)

    def start_preparation(self, preparation) -> None:
        CommandPreparation.run_on(self, preparation, exit_on_error=False)

    async def preparation_settled(self) -> bool:
        try:
            await CommandPreparation.wait_on(self)
        except WorkerFailed:
            # Preparation reports its original error through its own handler.
            return False
        return True

    def start_confirmation(self, reading) -> None:
        self.run_worker(reading, group='command-confirmation', exclusive=True)

    def reset_confirmed(self) -> None:
        self.query_one(CommandConfirmed).value = False

    def show_confirmation(self, text: str, confirmable: bool) -> None:
        self.query_one(CommandConfirmation).update(text)
        self.query_one(CommandConfirmed).display = confirmable

    def is_confirmed(self) -> bool:
        return self.query_one(CommandConfirmed).value

    def draft_failed(self, error: BaseException) -> None:
        self.app.show_error(error, self.definition.label)


class CommandDialog(CommandForm, DismissibleShadedScreen[dict[str, str | None]]):
    """The shared operation form in its modal presentation."""

    def compose(self) -> ComposeResult:
        with CommandBox():
            yield from super().compose()

    async def handle_submission(self, arguments: dict[str, str | None]) -> None:
        self.dismiss(arguments)

    def dismiss_control(self) -> None:
        self.dismiss(None)


class ScreenCommandOrigin(CommandOrigin):
    """The screen a command started on; its dialog opens only while that screen still shows."""

    def __init__(self, screen: Screen) -> None:
        self.screen = screen

    def current(self) -> bool:
        return self.screen.app.screen is self.screen

    async def edit(self, definition: TargetAction, title: str, fields: tuple[TargetField, ...],
                   core: CoreAccess) -> dict[str, str | None] | None:
        return await self.screen.app.push_screen_wait(CommandDialog(definition, title, fields, core))
