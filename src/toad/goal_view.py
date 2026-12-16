"""The original view capabilities consumed by source-bound goal controls."""

from pathlib import Path

from agent_comms.planning.goal_presentation import GoalExecutionControls
from agent_comms.ui_model.goal import GoalDisplay
from textual.widget import Widget
from toad.agent_binding import AgentConnection
from toad.core_event_carrier import CoreEventToadNode
from toad.goal_controls import GoalAction, GoalSource
from toad.goal_controls import GoalBarOwner
from toad.session_observation import GoalObservation
from toad.widgets.flash import Flash


class GoalView[Controls](CoreEventToadNode):
    """A real conversation retains its existing fields and source binding."""

    agent_binding: AgentConnection
    goal_source: GoalSource
    goal_controls: Controls
    goal_display: GoalDisplay
    goal_execution: GoalExecutionControls
    goal_observation: GoalObservation
    goal_bar: GoalBarOwner
    feedback: Flash
    prompt: Widget
    project_path: Path

    async def change_goal(self, action: type[GoalAction], text: str = "") -> None:
        await self.goal_controls.change(action, text)

    async def refresh_goal(self) -> None:
        await self.goal_observation.refresh()
