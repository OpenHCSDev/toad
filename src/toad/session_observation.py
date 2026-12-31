"""One coalesced read lifetime; each projection owns its source and reaction."""
from abc import ABC, abstractmethod
import asyncio
from weakref import ref

from agent_comms.coordination.errors import CoordinationReadUnavailable
from agent_comms.planning.goal_presentation import GoalSnapshot
from agent_comms.ui_model.delivery import DeliveryView
from agent_comms.ui_model.observation_wire import ObservationEnded
from agent_comms.planning.goals import GoalUnavailable
from python_introspect.nominal.field_codec import ReportedError
from toad.agent_binding import AgentConnection, NoAgentConnection
from toad.goal_controls import GoalSource


class SessionObservation(ABC):
    errors = (OSError, ValueError, CoordinationReadUnavailable, ObservationEnded)

    def __init__(self, view):
        self._view = ref(view)
        self.agent: AgentConnection = NoAgentConnection()
        self.revision = 0
        self.task = None

    @property
    def view(self):
        return self._view() if self._view is not None else None

    @property
    def active(self):
        return self.task is not None and not self.task.done()

    def source(self, view):
        """Where this projection reads: the view's agent, unless the projection says otherwise."""
        return view.agent_binding

    def invalidate(self):
        view = self.view
        if view is None or not view.is_attached:
            return
        self.source(view).invalidate_observation(self)

    def schedule(self, agent):
        self.agent = agent
        self.revision += 1
        if not self.active:
            self.task = asyncio.create_task(self._run())

    async def refresh(self):
        self.invalidate()
        task = self.task
        if task is not None:
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                # Source retirement owns cancellation of its read. A callback
                # awaiting that read must not cancel the retained UI pump.
                if self.view is None and task.cancelled() and not asyncio.current_task().cancelling():
                    return
                raise

    async def close(self):
        self._view = None
        self.revision += 1
        if self.active:
            self.task.cancel()
            await asyncio.gather(self.task, return_exceptions=True)
        self.task = None
        self.agent = NoAgentConnection()

    @staticmethod
    async def close_all(*observations: SessionObservation) -> None:
        """Join every independent observation before reporting close failures."""
        results = await asyncio.gather(
            *(observation.close() for observation in observations), return_exceptions=True,
        )
        errors = [result for result in results if isinstance(result, BaseException)]
        if errors:
            raise BaseExceptionGroup("Session observations failed to close", errors)

    def invalidate_from(self, agent: AgentConnection) -> None:
        """A notice from the bound owner requests a fresh read, not publication of its past value."""
        view = self.view
        if view is not None and self.source(view).matches_agent(agent):
            self.invalidate()

    async def _run(self):
        while (view := self.view) is not None and view.is_attached:
            revision = self.revision
            agent = self.agent
            try:
                result = await self.read(agent)
            except self.errors as error:
                if self.view is not view or not view.is_attached:
                    return
                if revision != self.revision or not self.source(view).matches_agent(agent):
                    continue
                self.failed(view, error)
                return
            if self.view is not view or not view.is_attached:
                return
            if revision != self.revision or not self.source(view).matches_agent(agent):
                continue
            self.publish(view, result)
            return

    @abstractmethod
    async def read(self, agent): ...

    @abstractmethod
    def publish(self, view, result): ...

    @abstractmethod
    def failed(self, view, error): ...


class GoalObservation(SessionObservation):
    """The goal a view shows, read from its GoalSource: a TUI session's agent, or the phone's
    comms goal source. A failed read keeps the last goal, marked unavailable.

    A refusal relayed from the comms service arrives as `ReportedError` (its declared type
    does not cross the wire), e.g. "The read requires the live native owner." for a thread
    whose owner is not running; the bar says "Goal state unavailable" instead of the read
    task dying unretrieved."""

    errors = (*SessionObservation.errors, ReportedError)

    def source(self, view) -> GoalSource:
        return view.goal_source

    async def read(self, agent: GoalSource) -> GoalSnapshot:
        return await agent.get_goal_snapshot()

    def publish(self, view, result: GoalSnapshot):
        view.goal_display = result.goal
        view.goal_execution = result.execution

    def failed(self, view, error):
        view.goal_display = GoalUnavailable(view.goal_display.snapshot)


class InputDeliveryObservation(SessionObservation):
    errors = (OSError, ValueError, RuntimeError, TimeoutError, KeyError)

    async def read(self, agent) -> DeliveryView:
        return await agent.input_delivery()

    def publish(self, view, result: DeliveryView):
        view.input_delivery = result

    def failed(self, view, error):
        view.input_delivery = view.input_delivery.failed(error)

    def require_owner(self, agent):
        if self.view is None or not self.view.is_attached or not self.view.agent_binding.matches_agent(agent):
            raise ValueError("The connected owner changed; inspect delivery again.")

    def current_owner(self):
        self.require_owner(self.agent)
        return self.agent

    async def history(self):
        agent = self.current_owner()
        while True:
            revision = self.revision
            result = await agent.input_delivery(include_history=True)
            self.require_owner(agent)
            if revision != self.revision:
                continue
            await self.refresh()
            self.require_owner(agent)
            if self.view.input_delivery.error:
                raise ValueError(self.view.input_delivery.error)
            if revision + 1 != self.revision or result.history_changed(self.view.input_delivery):
                continue
            return result.historical_records()

    async def dismiss_history(self):
        agent = self.current_owner()
        await agent.dismiss_historical_inputs()
        self.require_owner(agent)
        await self.refresh()
        self.require_owner(agent)
        if self.view.input_delivery.error:
            raise ValueError(self.view.input_delivery.error)
