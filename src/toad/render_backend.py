"""Nominal lifecycle contract for application-owned renderer clients."""

from __future__ import annotations

import asyncio
import pickle
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from contextvars import Context, ContextVar, copy_context
from dataclasses import dataclass
from functools import cached_property
from hashlib import sha256
from types import get_original_bases
from typing import ClassVar, Generic, TypeVar, cast, get_args, get_origin

from agent_comms.nominal.declared_family import DeclaredFamily

from toad.work_preparation import (
    UNSCOPED,
    ContentRevision,
    PreparationRuntime,
    PreparationScope,
    PreparationStorage,
    PreparationWork,
    PreparedResult,
    PreparedValue,
    SerializedStorage,
    UniqueRevision,
    WorkKey,
    WorkLane,
    WorkRenderer,
)

ResultT = TypeVar("ResultT")


def capture_submitted(submission: bytes) -> PreparedValue:
    """Run the serialized task carried by any renderer process transport."""
    task: RenderTask = pickle.loads(submission)
    return task.capture_result()

class RenderExecution(ABC, Generic[ResultT]):
    _matches_result: ClassVar[Callable[[object], bool]]

    def __init_subclass__(cls, **kwargs) -> None:
        for base in get_original_bases(cls):
            origin = get_origin(base)
            if origin is None or not issubclass(origin, RenderExecution):
                continue
            result_type, = get_args(base)
            if isinstance(result_type, TypeVar):
                break
            if get_origin(result_type) is tuple:
                item_type, repeated = get_args(result_type)
                if repeated is not Ellipsis:
                    raise TypeError("Render tuple results must declare their repeated item type")

                def matches(result: object) -> bool:
                    return isinstance(result, tuple) and all(isinstance(item, item_type) for item in result)
            else:
                def matches(result: object) -> bool:
                    return isinstance(result, result_type)
            cls._matches_result = staticmethod(matches)
            break
        super().__init_subclass__(**kwargs)

    async def complete(self, execution: Awaitable[ResultT]) -> ResultT:
        """Accept the actual completed worker result through this task's contract."""
        return self.accept_result(await execution)

    @abstractmethod
    def execute(self) -> ResultT:
        """Execute pure preparation in the renderer process."""

    def accept_result(self, result: object) -> ResultT:
        """Validate the result at a transport boundary."""
        if not type(self)._matches_result(result):
            raise TypeError(f"{type(self).__name__} returned an invalid renderer result")
        return cast(ResultT, result)


class RenderTask(RenderExecution[ResultT], PreparationStorage[ResultT], DeclaredFamily, affix="RenderTask"):
    """A nominal operation with an exact input and result contract."""

    def preparation_digest(self, work: RenderPreparation[ResultT]) -> bytes:
        """The content key of this task's inputs: the pickled task the child receives.

        A task carrying data that cannot change its result hashes only the rest.
        """
        return sha256(work.submission).digest()

    def capture_result(self) -> PreparedValue[ResultT]:
        """Store the result in the worker which produced it.

        The existing task storage declaration selects the representation carried
        by both renderer transports and retained by preparation. No intermediate
        consumer graph is needed merely to encode that same result again.
        """
        return self.store_result(self.execute())

    async def complete_capture(self, execution: Awaitable[object]) -> PreparedValue[ResultT]:
        return PreparedValue.accept(await execution)

    async def preparation_identity(self, work: RenderPreparation, runtime: PreparationRuntime) -> WorkKey:
        """External state requires independent work for each submission."""
        return WorkKey(type(work), UniqueRevision(), work.scope)

class ContentAddressedRenderTask(RenderTask[ResultT]):
    """Reusable input identity, independent of the result's storage declaration."""

    async def preparation_identity(self, work: RenderPreparation, runtime: PreparationRuntime) -> WorkKey:
        digest = await runtime.run_thread(self.preparation_digest, work)
        return WorkKey(type(work), ContentRevision(digest), work.scope)


class ReusableRenderTask(SerializedStorage[ResultT], ContentAddressedRenderTask[ResultT]):
    """Content-addressed work whose independent deliveries decode serialized data."""


class RendererWork(PreparationWork[ResultT]):
    lane = WorkLane.RENDER

    task: RenderTask[ResultT]

    async def execute(
        self, runtime: PreparationRuntime, key: WorkKey,
    ) -> PreparedResult[ResultT]:
        # `preparation_identity` already pickled `submission` off-loop for content-addressed
        # tasks; read the cached bytes directly and account size inline (three integer adds)
        # instead of burning two extra semaphore + thread-pool + GIL hops per render batch.
        submission = (
            self.submission
            if "submission" in self.__dict__
            else await runtime.run_thread(lambda: self.submission)
        )
        prepared = await runtime.renderer.capture_submitted(self.task, submission)
        return self.task.finish_prepared(key, prepared)

    @cached_property
    def submission(self) -> bytes:
        """The task pickled once, off the loop: the bytes a render child receives, and for
        most tasks also the bytes their cache key hashes. Pickling holds the interpreter
        lock, so pickling the same task twice made painting wait twice."""
        return pickle.dumps(self.task, protocol=5)


@dataclass(frozen=True)
class RenderPreparation(RendererWork[ResultT]):
    task: RenderTask[ResultT]
    scope: PreparationScope = UNSCOPED

    async def identity(self, runtime: PreparationRuntime) -> WorkKey:
        return await self.task.preparation_identity(self, runtime)


class Renderer(WorkRenderer):
    def __init__(self) -> None:
        self._submissions: set[asyncio.Task] = set()

    def start(self) -> None:
        """Begin owned startup: a member that owns worker processes acquires them here."""

    def native_owners(self) -> tuple[ContextVar, ...]:
        """The context variables naming the frontend's native owner of the waiting work.
        Qt keeps none in context; TextualOwners names Textual's message pump and Worker."""
        return ()

    def execution_context(self) -> Context:
        """Detached work borrows ambient facts, never its waiter's native owner.

        Preparation can outlive an evicted widget. App/backend context remains
        available, but the consumer owns the native message pump and Worker,
        not to shared data preparation or its completion callbacks.
        """
        owners = self.native_owners()
        context = Context()
        for variable, value in copy_context().items():
            if variable not in owners:
                context.run(variable.set, value)
        return context

    @staticmethod
    async def wait_for_work(pending: asyncio.Future) -> None:
        """A cancelled consumer releases its wait, not accepted execution.

        Python 3.14 wait removes its callback on cancellation but leaves the
        awaited-by edge on a pending job. Close that original edge at the same
        boundary; otherwise shared work retains completed native consumers.
        """
        waiter = asyncio.current_task()
        try:
            await asyncio.wait((pending,))
        finally:
            if waiter is not None:
                asyncio.future_discard_from_awaited_by(pending, waiter)

    def _submission_finished(self, task: asyncio.Task) -> None:
        self._submissions.discard(task)
        if not task.cancelled():
            task.exception()

    async def prepare(self, task: RenderTask[ResultT]) -> None:
        """Warm a task; retained clients need no consumer delivery copy.

        A renderer without retained resources still owns execution and result
        validation through capture. PreparedRenderer supplies the bounded
        preparation lifetime while foreground consumers continue to submit.
        """
        await self.capture(task)

    async def submit(self, task: RenderTask[ResultT]) -> ResultT:
        """Deliver one independent result from the worker's captured value."""
        context = self.execution_context()
        running = asyncio.create_task(self._submit(task), name="renderer-delivery", context=context)
        self._submissions.add(running)
        running.add_done_callback(self._submission_finished, context=context)
        try:
            await self.wait_for_work(running)
            return running.result()
        except asyncio.CancelledError:
            running.cancel()
            raise

    async def _submit(self, task: RenderTask[ResultT]) -> ResultT:
        prepared = await self.capture(task)
        delivery = asyncio.create_task(
            prepared.deliver_accepted(task),
            name="renderer-materialize",
        )
        try:
            await self.wait_for_work(delivery)
        except asyncio.CancelledError:
            # Cancelling a consumer cannot stop an already-running decoder.
            # Keep this submission owned until its actual delivery worker exits.
            await self.wait_for_work(delivery)
            if not delivery.cancelled():
                delivery.exception()
            raise
        return delivery.result()

    async def _close_submissions(self) -> None:
        if self._submissions:
            await asyncio.gather(*tuple(self._submissions), return_exceptions=True)

    @abstractmethod
    async def capture(self, task: RenderTask[ResultT]) -> PreparedValue[ResultT]:
        """Prepare one typed result, keeping its work slot until execution finishes."""

    async def capture_submitted(
        self, task: RenderTask[ResultT], submission: bytes,
    ) -> PreparedValue[ResultT]:
        """Prepare a task its preparation already pickled: the bytes a worker receives."""
        return await self.capture(task)


class PreparedRenderer(Renderer):
    """Expose the existing renderer API through shared preparation by default."""

    def __init__(self, runtime: PreparationRuntime) -> None:
        super().__init__()
        self.runtime = runtime

    async def submit(self, task: RenderTask[ResultT]) -> ResultT:
        return await task.complete(self.runtime.submit(RenderPreparation(task)))

    async def capture(self, task: RenderTask[ResultT]) -> PreparedValue[ResultT]:
        _, prepared = await self.runtime._prepare(RenderPreparation(task))
        return prepared

    async def prepare(self, task: RenderTask[ResultT]) -> None:
        await self.runtime.prepare(RenderPreparation(task))

    async def aclose(self) -> None:
        await self._close_submissions()
        await self.runtime.aclose()
