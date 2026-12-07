"""Base thread presentation read and its settled outcomes, free of ACP SDK imports."""

from __future__ import annotations

from dataclasses import dataclass

from agent_comms.planning.goal_presentation import GoalSnapshot, IdleGoalExecution
from agent_comms.planning.goals import NoGoal
from agent_comms.registry.thread_presentation import ThreadPresentation


class ThreadReadOutcome:
    """Whether a captured thread read settled; an obsolete read presents nothing."""

    def present(self, consumer) -> None:
        pass


@dataclass(frozen=True)
class SettledThreadRead(ThreadReadOutcome):
    presentation: ThreadPresentation

    def present(self, consumer) -> None:
        consumer(self.presentation)


class ThreadRead:
    """A presentation read, with settlement owned by its captured source."""

    def settle(self, presentation: ThreadPresentation) -> ThreadReadOutcome:
        return SettledThreadRead(presentation)

    async def goal_snapshot(self, transcripts) -> GoalSnapshot:
        return GoalSnapshot(NoGoal(), IdleGoalExecution())

    async def reconcile(self, transcripts) -> None:
        """An uncaptured read has no owner snapshot to reconcile."""
