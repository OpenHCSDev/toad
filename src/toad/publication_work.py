from __future__ import annotations

import asyncio
from dataclasses import dataclass

from agent_comms.coordination.errors import TranscriptChanged


class PublicationWork:
    """No publication is running: nothing to cancel or join, and a commit has nothing to settle."""

    @property
    def is_finished(self) -> bool:
        return True

    def runs(self, worker: object) -> bool:
        """Whether ``worker``, the frontend's handle on running work, is this publication."""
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
