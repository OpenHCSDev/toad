"""Edit the current goal as a draft without replacing its identity."""

from collections.abc import Awaitable, Callable
from functools import partial

from agent_comms.coordination.errors import Refused
from agent_comms.planning.goals import Goal
from metaclass_registry.mro_dispatch import handles
from agent_comms.projects.checkouts import Checkout
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup
from textual.events import Mount
from textual.widgets import Button, Static

from toad.core import events as core_events
from toad.core.input_events import UserInputSubmitted
from toad.core_event_carrier import CoreEventReceiver
from toad.native_style import (
    AutoHeight,
    MutedText,
    RightMargin,
    SpacedAround,
    SpacedBelow,
)
from toad.screens.keymap import ThreeRowMaxHeight
from toad.screens.modal import (
    CenteredScreen,
    DismissibleScreen,
    ModalPanel,
    ShadedScreen,
)
from toad.widget_contracts import TakesInputContract
from toad.widgets.acting_button import ConfirmButton, Confirms, DismissButton
from toad.widgets.channel_prompt import DraftPrompt
from toad.widgets.goal_text import goal_mention_candidates


class GoalEditPanel(AutoHeight, ModalPanel):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = "85%"
        self.styles.max_height = "90%"
        self.styles.padding = 1


class GoalEditor(SpacedAround, DraftPrompt, AutoHeight):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.dock = "none"
        self.styles.max_height = 20


class GoalEditProgress(ThreeRowMaxHeight, SpacedBelow, MutedText, AutoHeight, Static):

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


class GoalEdit(TakesInputContract, Confirms, ShadedScreen, CenteredScreen, CoreEventReceiver, DismissibleScreen[None]):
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
        self.observe_core(self.app.coordination_access.events)
        self.run_worker(self.read_mentions(), group="mentions", exclusive=True)

    @handles(core_events.SidebarPresented)
    async def sidebar_presented(self, event: core_events.SidebarPresented) -> None:
        await self.read_mentions()

    async def read_mentions(self) -> None:
        """Offer the sidebar's threads after an @, and follow each sidebar answer while the
        editor is open. A snapshot taken when it opened stayed empty if the sidebar had not
        answered yet, and the editor offered no completions until it was closed."""
        app = self.app
        observed = await app.preparation.run_thread(app.coordination_access.observation.observed)
        self.editor.set_mention_candidates(goal_mention_candidates(observed))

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
