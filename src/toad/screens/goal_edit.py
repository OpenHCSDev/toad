"""Edit the current goal as a draft without replacing its identity."""

from collections.abc import Awaitable, Callable
from functools import partial

from agent_comms.coordination.errors import Refused
from agent_comms.planning.goals import Goal
from agent_comms.projects.checkouts import Checkout
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup
from textual.events import Mount
from textual.widgets import Button, Static

from toad.client.goal_mentions import GoalEditorMentions, GoalMentionRead
from toad.core.input_events import UserInputSubmitted
from toad.core_event_carrier import CoreEventReceiver
from toad.native_style import AutoHeight, AutoSpaced, AutoSpacedBelow, MutedText, RightMargin
from toad.screens.keymap import ThreeRowMaxHeight
from toad.screens.modal import CenteredScreen, DismissibleShadedScreen, ModalPanel
from toad.widget_contracts import TakesInputContract
from toad.widgets.acting_button import ConfirmButton, Confirms, DismissButton
from toad.widgets.channel_prompt import MentionPrompt


class GoalEditPanel(AutoHeight, ModalPanel):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = "85%"
        self.styles.max_height = "90%"
        self.styles.padding = 1


class GoalEditor(AutoSpaced, MentionPrompt):
    """Mention-enabled goal editor without a conversation or delivery authority."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.dock = "none"
        self.styles.max_height = 20

    @property
    def holds_input(self) -> bool:
        return False


class GoalEditProgress(ThreeRowMaxHeight, AutoSpacedBelow, MutedText, Static):
    pass


class GoalEditError(Static):
    """Why the backend refused the edit."""


class GoalEditButtons(AutoHeight, HorizontalGroup):
    """Its look is its bases."""


class GoalEditButton(RightMargin, Button):
    """Its look is its bases."""


class GoalSave(ConfirmButton, GoalEditButton):
    """Saves the edited objective."""


class GoalCancel(DismissButton, GoalEditButton):
    """Leaves the objective as it was."""


class GoalEdit(
    TakesInputContract,
    GoalEditorMentions,
    Confirms,
    CoreEventReceiver,
    DismissibleShadedScreen[None],
):
    AUTO_FOCUS = "ChannelTextArea"

    def __init__(
        self,
        goal: Goal,
        *,
        project: Checkout,
        on_save: Callable[[str], Awaitable[None]],
    ):
        super().__init__()
        self.goal = goal
        self.on_save = on_save
        self.saving = False
        self.editor = GoalEditor(project=project)

    def compose(self) -> ComposeResult:
        with GoalEditPanel():
            yield Static(
                "Edit objective · @ mentions · Tab completes · Enter saves",
                markup=False,
            )
            yield self.editor
            if self.goal.progress:
                yield GoalEditProgress(
                    f"Progress (read-only): {self.goal.progress}",
                    markup=False,
                )
            yield GoalEditError("", markup=False)
            with GoalEditButtons():
                yield GoalSave("Save", variant="primary")
                yield GoalCancel("Cancel")

    @on(Mount)
    def on_mount(self) -> None:
        self.editor.text = self.goal.text
        self.open_mentions()

    def run_mention_read(self, read: Callable[[], Awaitable[None]]) -> None:
        """The screen's worker, which ends with the screen."""
        self.run_worker(read(), group=GoalMentionRead.group, exclusive=GoalMentionRead.exclusive)

    def take_input(self, event: UserInputSubmitted) -> None:
        self.run_worker(partial(self.save, event.body), group="submit", exclusive=False)

    async def save(self, text: str) -> None:
        if not text.strip() or self.saving:
            return
        self.saving = True
        save_button = self.query_one(GoalSave)
        save_button.disabled = True
        try:
            await self.on_save(text.strip())
        except Refused as error:
            self.query_one(GoalEditError).update(str(error))
        else:
            self.dismiss()
        finally:
            self.saving = False
            save_button.disabled = False

    async def confirm(self) -> None:
        await self.save(self.editor.text)

    def dismiss_control(self) -> None:
        if not self.saving:
            super().dismiss_control()
