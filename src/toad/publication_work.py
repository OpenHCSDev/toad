from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import Self

from agent_comms.coordination.errors import TranscriptChanged
from textual.dom import DOMNode
from textual.worker import Worker, WorkerCancelled
from toad.worker_group import WorkerGroup


class PublicationWork:
    """No publication is running: nothing to cancel or join, and a commit has nothing to settle."""

    @property
    def is_finished(self) -> bool:
        return True

    def runs(self, worker: Worker) -> bool:
        return False

    def cancel(self) -> None:
        pass

    async def joined(self) -> None:
        """Cancel this work and wait until it has stopped."""

    async def settled(self) -> None:
        """Wait for the commit this work publishes; with none running, the transcript moved on."""
        raise TranscriptChanged()

NO_PUBLICATION_WORK = PublicationWork()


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


@dataclass(frozen=True)
class TaskPublicationWork(PublicationWork):
    """A publication running as a task on the native asyncio loop (Qt's, through qasync)."""

    task: asyncio.Task
    exclusive: bool = False
    """An exclusive publication (the window's commit) supersedes a running one of its kind."""

    @property
    def is_finished(self) -> bool:
        return self.task.done()

    def runs(self, worker: object) -> bool:
        return worker is self.task

    def cancel(self) -> None:
        self.task.cancel()

    async def joined(self) -> None:
        self.task.cancel()
        try:
            await self.task
        except asyncio.CancelledError:
            pass

    async def settled(self) -> None:
        await asyncio.shield(self.task)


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
