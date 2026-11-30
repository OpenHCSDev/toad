"""Where a thread's branch of the conversation tree is read (`toad.client.thread_branch`)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from agent_comms.transport.tools.sidebar import CommsThreadBranchTool, ThreadBranch


class BranchSource(ABC):
    """Where a thread's branch is read."""

    @abstractmethod
    def invalidate_observation(self, observation) -> None:
        """Ask `observation` to read this source again."""

    def matches_agent(self, source: BranchSource) -> bool:
        return source == self


class NoBranchSource(BranchSource):
    """A conversation that names no thread of this bus: nothing to read."""

    def invalidate_observation(self, observation) -> None:
        """There is no branch to read again."""


@dataclass(frozen=True)
class ThreadBranchSource(BranchSource):
    """One thread's branch, answered by the Core its conversation observes."""

    access: object
    root: str
    thread: str

    def invalidate_observation(self, observation) -> None:
        observation.schedule(self)

    def call(self, request):
        return self.access.observing(self.root).core.call(request)

    def read(self) -> ThreadBranch:
        return self.call(CommsThreadBranchTool(thread=self.thread))
