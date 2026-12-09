"""The worker, timer or task a widget holds before it has scheduled anything."""

from __future__ import annotations

import asyncio

type UnitTask = asyncio.Task[None]
type UnitFuture = asyncio.Future[None]


class NoWorker:
    """No work was scheduled; queries need no absence branch or native task."""

    @property
    def is_finished(self) -> bool:
        return True

    @property
    def is_running(self) -> bool:
        return False

    @property
    def error(self) -> None:
        return None


class NoTimer:
    """No timer was set; stopping it does nothing, so holders never test for absence."""

    def stop(self) -> None:
        pass


class NoTask:
    """No asyncio task has started yet; callers need no absence branch."""

    def done(self) -> bool:
        return True

    def cancel(self) -> None:
        """Nothing runs to cancel."""


NO_TIMER = NoTimer()
NO_TASK = NoTask()
