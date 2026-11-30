"""Where a thread's branch of the conversation tree is read (`toad.client.thread_branch`)."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

from agent_comms.messaging.channel_targets import PersonalChannelTarget
from agent_comms.messaging.display_references import CurrentDisplayReferences, ThreadNames
from agent_comms.transport.tools.sidebar import CommsThreadBranchTool, ThreadBranch


class BranchSource(ABC):
    """Where a thread's branch is read."""

    def channel_name(self, names: ThreadNames) -> str:
        """The thread's own channel, where this bus has one."""
        return ""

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

    def channel_name(self, names: CurrentDisplayReferences) -> str:
        """Named by the thread as it is called now: a tab keeps the name it opened with, which
        Core's names still answer."""
        return PersonalChannelTarget.address(names.targets[self.thread].name) if self.thread in names.targets else ""

    def invalidate_observation(self, observation) -> None:
        observation.schedule(self)

    def call(self, request):
        return self.access.observing(self.root).core.call(request)

    def read(self) -> ThreadBranch:
        return self.call(CommsThreadBranchTool(thread=self.thread))
