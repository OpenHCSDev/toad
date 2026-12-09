"""Bounded, app-owned CPU workers for data-only rendering preparation.

Callables must be importable module-level functions; arguments and results must
be picklable data, never widgets, apps, or core services. Spawn entry points must
use the usual ``if __name__ == "__main__"`` guard. Importing this module or
constructing a pool starts no processes.

The workers are the platform's (``WorkerStart``): fresh interpreters on a desktop, forks of
the application on Android. There is one pool on every platform; rendering never runs on a
thread of the UI's interpreter.
"""

import asyncio
import os
from collections.abc import Awaitable, Callable
from typing import TypeVar

from agent_comms.execution import launch_root
from agent_comms.execution.child_process import ProcessName, WorkerStart
from agent_comms.execution.helper_workers import HelperWorkers
from agent_comms.execution.thread_launch import ThreadLaunch

from toad.no_worker import UnitTask
from toad.render_backend import Renderer, RenderTask, capture_submitted
from toad.work_preparation import PreparedValue

Result = TypeVar("Result")
RENDER_WORKER_PROCESS = ProcessName("toad-render")


def _initialize_worker() -> None:
    """Acquire ingress and rendering declarations without an agent identity.

    These application workers serve both rendering and ACP validation. Finish
    the required SDK and body rendering imports during their own startup,
    before a notification or recent page lends them a task. Editor and patch
    implementations remain owned by those tasks, rather than Markdown startup.
    No notification or rendering job is made.
    """
    RENDER_WORKER_PROCESS.publish()
    ThreadLaunch.strip(os.environ)
    from toad import render_tasks  # noqa: F401 -- declare worker rendering capabilities
    from toad.acp import (
        sdk_boundary,  # noqa: F401 -- declare worker ingress capabilities
    )
    launch_root.started()


class RenderProcessPool(Renderer):
    """A lazy, single-event-loop process pool with bounded submitted work.

    ``max_pending`` includes both queued and running jobs, even when their
    callers have been canceled. Cancellation discards delivery to that caller;
    it does not stop CPU work or free its slot early. Every accepted task executes in its worker. The application must await ``aclose()`` before closing its loop.

    Shutdown rejects new work, wakes callers waiting for a slot, cancels jobs which have
    not started, and joins running jobs off-loop. Running functions must finish:
    shutdown is graceful, not a hard timeout or forced process termination.
    Canceling an aclose waiter leaves the owned shutdown task running; another
    aclose call can await the same teardown.
    """

    def __init__(self, start: WorkerStart, max_workers: int = 2,
                 max_pending: int = 4) -> None:
        super().__init__()
        self._start = start
        for name, value in (("max_workers", max_workers), ("max_pending", max_pending)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self._max_workers = max_workers
        self._max_pending = max_pending
        self._executor: HelperWorkers | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending: set[Awaitable[object]] = set()
        self._changed = asyncio.Event()
        self._closed = False
        self._shutdown: UnitTask | None = None

    @property
    def closed(self) -> bool:
        """Whether shutdown has begun (and further submissions are rejected)."""
        return self._closed

    def _bind_loop(self) -> asyncio.AbstractEventLoop:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        elif self._loop is not loop:
            raise RuntimeError("RenderProcessPool must be used on its owning event loop")
        return loop

    def _finished[Value](self, future: asyncio.Future[Value]) -> None:
        self._pending.discard(future)
        # Retrieve errors even when the original caller abandoned its result.
        if not future.cancelled():
            future.exception()
        self._changed.set()

    def start(self) -> None:
        """Acquire real workers when the application selects this renderer."""
        self.acquire_executor()

    def acquire_executor(self) -> HelperWorkers:
        """Acquire and return this pool's workers through their start's owner. They exist
        from here on: a pool started lazily by the first page read held every frontend's
        first transcript blank for its workers' startup."""
        if self._closed:
            raise RuntimeError("RenderProcessPool is closed")
        if self._executor is None:
            self._start.prepare()
            self._executor = self._start.workers(self._max_workers, _initialize_worker)
            self._executor.start()
        return self._executor

    async def run[*Args, Value](self, function: Callable[[*Args], Value], *args: *Args) -> Value:
        """Execute a data-only function in a child, propagating its result/error."""
        loop = self._bind_loop()
        while not self._closed and len(self._pending) >= self._max_pending:
            self._changed.clear()
            await self._changed.wait()
        if self._closed:
            raise RuntimeError("RenderProcessPool is closed")
        executor = self.acquire_executor()
        # No await between accepting and registering work: both happen together on
        # the owning loop. Waiting never propagates caller cancellation to the
        # underlying future (or logs an abandoned exception via shield).
        future: asyncio.Future[Value] = asyncio.wrap_future(
            executor.submit(function, *args), loop=loop
        )
        self._pending.add(future)
        future.add_done_callback(self._finished, context=self.execution_context())
        await self.wait_for_work(future)
        return future.result()

    async def capture(self, task: RenderTask[Result]) -> PreparedValue[Result]:
        """Submit a typed rendering operation to the persistent app-owned pool."""
        return await task.complete_capture(self.run(task.capture_result))

    async def capture_submitted(
        self, task: RenderTask[Result], submission: bytes,
    ) -> PreparedValue[Result]:
        """Send the bytes preparation already pickled. The executor pickles a bytes object
        as a copy, so the task is never pickled again on the UI interpreter."""
        return await task.complete_capture(self.run(capture_submitted, submission))

    async def aclose(self) -> None:
        """Asynchronously join this pool; safe to call concurrently or repeatedly."""
        self._bind_loop()
        self._closed = True
        self._changed.set()
        if self._executor is None:
            await super().aclose()
            return
        if self._shutdown is None:
            self._shutdown = asyncio.create_task(self._join(), name="render-process-shutdown", context=self.execution_context())
        await self.wait_for_work(self._shutdown)
        self._shutdown.result()

    async def _join(self) -> None:
        assert self._executor is not None
        await super().aclose()
        if not self._pending:
            # Idle workers owe nothing; joining them would wait out their start (spawn and
            # _initialize_worker, about 1.7 s) only so they can exit.
            self._executor.terminate_workers()
        await asyncio.to_thread(self._executor.shutdown, wait=True, cancel_futures=True)
        # Drain result callbacks before teardown is reported complete.
        if self._pending:
            await asyncio.gather(*tuple(self._pending), return_exceptions=True)
