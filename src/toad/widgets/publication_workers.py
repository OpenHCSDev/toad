from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Self

from textual.dom import DOMNode
from textual.worker import Worker, WorkerCancelled
from toad.publication_work import PublicationWork
from toad.worker_group import WorkerGroup


@dataclass(frozen=True)
class RunningPublicationWork(PublicationWork):
    worker: Worker[None]

    @property
    def is_finished(self) -> bool:
        return self.worker.is_finished

    def runs(self, worker: Worker) -> bool:
        return worker is self.worker

    def cancel(self) -> None:
        self.worker.cancel()

    async def joined(self) -> None:
        self.worker.cancel()
        try:
            await self.worker.wait()
        except WorkerCancelled:
            pass

    async def settled(self) -> None:
        await self.worker.wait()


class StartedPublicationWork(WorkerGroup, RunningPublicationWork):
    """A publication worker of one kind, started and joined through that kind."""

    @classmethod
    def start(cls, view: DOMNode, task: Callable[[], object]) -> Self:
        return cls(cls.run_on(view, task))

    @classmethod
    def cancelled_work(cls, view: DOMNode) -> tuple[Self, ...]:
        return tuple(map(cls, cls.cancel_all(view)))


class WindowPublicationWork(StartedPublicationWork):
    """Publishes the window's commits; a newer request supersedes a running one."""

    exclusive = True


class SourcePublicationWork(StartedPublicationWork):
    """Reads the queued source publications in order."""
