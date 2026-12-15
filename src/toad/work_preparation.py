"""Shared, bounded worker work: identity, execution and reuse are separate policies."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections import OrderedDict
from collections.abc import Awaitable, Callable, Coroutine
from contextvars import Context
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum
import pickle
from sys import getsizeof
from typing import ClassVar, Generic, TypeVar, cast

from toad.no_worker import UnitTask

ResultT = TypeVar("ResultT")


class WorkLane(Enum):
    MODEL = "model"
    RENDER = "render"


class PreparationScope:
    """A snapshot lifetime token; never holds its widget or application owner."""

    def __init__(self) -> None:
        self._closed = False

    @property
    def closed(self) -> bool:
        return self._closed

    def close(self) -> None:
        self._closed = True


class Unscoped(PreparationScope):
    """Work no snapshot lifetime bounds: it never closes."""

    def close(self) -> None:
        """Nothing owns unscoped work's lifetime."""


UNSCOPED = Unscoped()


class SizedEntry(ABC):
    """A preparation key or cached value that declares its bounded byte charge."""

    __slots__ = ()

    @property
    @abstractmethod
    def size(self) -> int: ...


class WorkRevision(SizedEntry):
    """A key's declared, bounded metadata charge; never a source graph."""


class UniqueRevision(WorkRevision):
    size: ClassVar[int] = 32


@dataclass(frozen=True)
class ContentRevision(WorkRevision):
    digest: bytes
    size: ClassVar[int] = 96


@dataclass(frozen=True)
class WorkKey:
    kind: type
    revision: WorkRevision
    scope: PreparationScope = UNSCOPED


class PreparedValue(SizedEntry, Generic[ResultT]):
    """Declaration-selected retained representation, delivered only by a worker."""

    __slots__ = ()

    @classmethod
    def accept(cls, value: object) -> PreparedValue:
        """Accept the private renderer's declaration-selected representation."""
        if not isinstance(value, cls):
            raise TypeError("Expected a prepared rendering value")
        return value

    @abstractmethod
    def materialize(self) -> ResultT:
        """Return independent mutable data to one consumer."""

    async def deliver(self, scheduler: ThreadScheduler) -> ResultT:
        """Materialize on a worker thread when isolation copies or deserializes data."""
        return await scheduler.run_thread(self.materialize)

    async def deliver_accepted(self, task) -> ResultT:
        """Materialize and validate through `task.accept_result`, offloading only when needed."""
        return await asyncio.to_thread(lambda: task.accept_result(self.materialize()))


@dataclass(frozen=True, slots=True)
class CopiedValue(PreparedValue[ResultT]):
    value: ResultT
    size: int

    def materialize(self) -> ResultT:
        return deepcopy(self.value)


@dataclass(frozen=True, slots=True)
class ShallowCopiedValue(PreparedValue[ResultT]):
    """A cached immutable-payload dataclass whose per-consumer copy is a shallow `replace`
    (such as `PreparedTranscriptPage`): delivered directly on the event loop without a
    gratuitous `asyncio.to_thread` hop."""

    value: ResultT
    size: int

    def materialize(self) -> ResultT:
        return replace(self.value)

    async def deliver(self, scheduler: ThreadScheduler) -> ResultT:
        return replace(self.value)

    async def deliver_accepted(self, task) -> ResultT:
        return task.accept_result(replace(self.value))


@dataclass(frozen=True, slots=True)
class DirectValue(PreparedValue[ResultT]):
    """A one-shot result the caller owns outright: not cached across consumers, so no
    deepcopy at delivery (one-shot ``PreparationStorage``). Delivering it
    directly avoids a gratuitous `asyncio.to_thread` hop (and CPython GIL contention with
    the GUI thread) just to return an already-owned reference."""

    value: ResultT
    size: int = 0

    def materialize(self) -> ResultT:
        return self.value

    async def deliver(self, scheduler: ThreadScheduler) -> ResultT:
        return self.value

    async def deliver_accepted(self, task) -> ResultT:
        return task.accept_result(self.value)


@dataclass(frozen=True, slots=True)
class SerializedValue(PreparedValue[ResultT]):
    payload: bytes

    @property
    def size(self) -> int:
        return getsizeof(self.payload) + getsizeof(self)

    def materialize(self) -> ResultT:
        # Only bytes encoded from this runtime's own prepared results enter here.
        return pickle.loads(self.payload)


def serialize_result(result: ResultT) -> SerializedValue[ResultT]:
    payload = pickle.dumps(result, protocol=5)
    return SerializedValue(payload)


type PreparedResult[ResultT] = tuple[PreparedValue[ResultT], int, PreparationStorage[ResultT]]


class PreparationStorage[ResultT](ABC):
    """The producing operation owns representation, cost and reuse policy."""

    def result_size(self, result: ResultT) -> int:
        return 0

    def store_result(self, result: ResultT) -> PreparedValue[ResultT]:
        return DirectValue(result)

    def finish_result(self, key: WorkKey, result: ResultT) -> PreparedResult[ResultT]:
        """Finish representation and retained cost within the executing worker.

        Structured source keys declare their metadata charge alongside the
        result, before returning to the runtime's cache owner.
        Unretained work still owns independent delivery, without retained cost.
        """
        return self.finish_prepared(key, self.store_result(result))

    def finish_prepared(
        self, key: WorkKey, prepared: PreparedValue[ResultT],
    ) -> PreparedResult[ResultT]:
        """Account for the original representation without encoding it again."""
        return prepared, 0, self

    def cache_result(
        self,
        runtime: PreparationRuntime,
        key: WorkKey,
        prepared: PreparedValue[ResultT],
        size: int,
    ) -> None:
        """Unretained work delivers its result without occupying runtime cache bytes."""


class ReusableStorage(PreparationStorage[ResultT]):
    @abstractmethod
    def result_size(self, result: ResultT) -> int:
        """Reusable producers declare their payload charge."""

    def store_result(self, result: ResultT) -> PreparedValue[ResultT]:
        return CopiedValue(result, self.result_size(result))

    def finish_prepared(
        self, key: WorkKey, prepared: PreparedValue[ResultT],
    ) -> PreparedResult[ResultT]:
        return prepared, prepared.size + getsizeof(key) + key.revision.size, self

    def cache_result(
        self,
        runtime: PreparationRuntime,
        key: WorkKey,
        prepared: PreparedValue[ResultT],
        size: int,
    ) -> None:
        runtime._retain_result(key, prepared, size)


class RetainedBytesStorage(ReusableStorage[ResultT]):
    """Reusable storage whose result declares its payload charge via ``retained_bytes``."""

    def result_size(self, result: ResultT) -> int:
        return result.retained_bytes


class SerializedStorage(ReusableStorage[ResultT]):
    def store_result(self, result: ResultT) -> PreparedValue[ResultT]:
        return serialize_result(result)


class PreparationWork(ABC, Generic[ResultT]):
    """Identity and execution; stored results name their actual storage owner."""

    @property
    @abstractmethod
    def lane(self) -> WorkLane:
        """Separate work slots for models and potentially slow rendering."""

    @abstractmethod
    async def identity(self, runtime: PreparationRuntime) -> WorkKey:
        """Describe all source revision and presentation inputs to this result."""

    @abstractmethod
    async def execute(
        self, runtime: PreparationRuntime, key: WorkKey,
    ) -> PreparedResult[ResultT]:
        """Complete result storage and accounting through the worker policy."""


class ReusableWork(ReusableStorage[ResultT], PreparationWork[ResultT]):
    """Mixin for results whose declared identity fully describes their inputs."""

class ScopedWork(PreparationWork[ResultT]):
    @property
    @abstractmethod
    def work_key(self) -> WorkKey:
        """An owner-declared snapshot key, without retaining that owner."""

    async def identity(self, runtime: PreparationRuntime) -> WorkKey:
        return self.work_key


class ThreadWork(PreparationStorage[ResultT], PreparationWork[ResultT]):
    lane = WorkLane.MODEL

    @abstractmethod
    def prepare(self) -> ResultT:
        """Prepare captured data on a worker thread."""

    async def execute(
        self, runtime: PreparationRuntime, key: WorkKey,
    ) -> PreparedResult[ResultT]:
        return await runtime.run_thread(lambda: self.finish_result(key, self.prepare()))


class WorkRenderer(ABC):
    """The renderer boundary PreparationRuntime submits work through and shuts down."""

    @abstractmethod
    def execution_context(self) -> Context: ...

    @staticmethod
    @abstractmethod
    async def wait_for_work(pending: asyncio.Future) -> None: ...

    @abstractmethod
    async def capture_submitted(self, task, submission: bytes) -> PreparedValue: ...

    @abstractmethod
    async def aclose(self) -> None: ...


class ThreadScheduler:
    """Run a declared operation while preserving its result type."""

    async def run_thread[*Args, Value](
        self, function: Callable[[*Args], Value], *args: *Args
    ) -> Value:
        return await asyncio.to_thread(function, *args)



class BoundedSlotRunner:
    """Bounded concurrency slot owner that holds each slot until its task truly finishes."""

    def __init__(self, limit: int) -> None:
        self._slots = asyncio.Semaphore(limit)
        self.pending: set[asyncio.Task[object]] = set()

    async def run[Value](
        self,
        coro_factory: Callable[[], Coroutine[object, object, Value]],
        *,
        name: str,
        context: Context | None = None,
        wait: Callable[[asyncio.Task[Value]], Awaitable[object]] | None = None,
        before_spawn: Callable[[], None] | None = None,
    ) -> Value:
        await self._slots.acquire()
        try:
            if before_spawn is not None:
                before_spawn()
            task = asyncio.create_task(coro_factory(), name=name, context=context)
        except BaseException:
            self._slots.release()
            raise
        tracked = cast(asyncio.Task[object], task)
        self.pending.add(tracked)
        tracked.add_done_callback(self._finished, context=context)
        if wait is None:
            await asyncio.wait((task,))
        else:
            await wait(task)
        if before_spawn is not None:
            before_spawn()
        return task.result()

    def _finished(self, task: asyncio.Task[object]) -> None:
        self.pending.discard(task)
        if not task.cancelled():
            task.exception()
        self._slots.release()

    async def aclose(self) -> None:
        if self.pending:
            await asyncio.gather(*tuple(self.pending), return_exceptions=True)


class PreparationRuntime(ThreadScheduler):
    """Application-owned cache and in-flight work shared across every consumer.

    Model and render work use separate slots, so a backlog of CPU rendering
    cannot consume all model slots. A waiter cancellation leaves actual work
    held until completion. Cached results are materialized on worker delivery:
    native consumers may mutate tokens without corrupting another view's result.
    """

    def __init__(self, renderer: WorkRenderer, *, max_entries: int = 256,
                 max_bytes: int = 64 * 1024 * 1024, max_pending: int = 32) -> None:
        for name, value in (("max_entries", max_entries), ("max_bytes", max_bytes), ("max_pending", max_pending)):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self.renderer = renderer
        self.max_entries, self.max_bytes, self.max_pending = max_entries, max_bytes, max_pending
        self._ready: OrderedDict[WorkKey, tuple[PreparedValue, int]] = OrderedDict()
        self._pending: dict[WorkKey, asyncio.Task[PreparedValue]] = {}
        self._admitted = dict.fromkeys(WorkLane, 0)
        self._thread_runner = BoundedSlotRunner(8)
        self._changed = asyncio.Event()
        self._closed = False
        self._shutdown: UnitTask | None = None
        self.retained_bytes = 0
        self.hits = self.misses = self.shared = 0

    async def run_thread[*Args, Value](
        self, function: Callable[[*Args], Value], *args: *Args
    ) -> Value:
        def ensure_open() -> None:
            if self._closed:
                raise asyncio.CancelledError

        ensure_open()
        return await self._thread_runner.run(
            lambda: asyncio.to_thread(function, *args),
            name="preparation-thread",
            context=self.renderer.execution_context(),
            wait=self.renderer.wait_for_work,
            before_spawn=ensure_open,
        )

    def discard_scope(self, scope: PreparationScope) -> None:
        scope.close()
        for key in tuple(self._ready):
            if key.scope is scope:
                _, size = self._ready.pop(key)
                self.retained_bytes -= size
        self._changed.set()

    async def submit(self, work: PreparationWork[ResultT]) -> ResultT:
        key, result = await self._prepare(work)
        return cast(ResultT, await self._deliver(key, result))

    async def prepare(self, work: PreparationWork[ResultT]) -> None:
        """Warm the original bounded resource without copying an unused result."""
        await self._prepare(work)

    async def _prepare(
        self, work: PreparationWork[ResultT],
    ) -> tuple[WorkKey, PreparedValue[ResultT]]:
        if self._closed:
            raise asyncio.CancelledError
        key = await work.identity(self)
        while True:
            if self._abandoned(key):
                raise asyncio.CancelledError
            if cached := self._ready.get(key):
                self._ready.move_to_end(key)
                self.hits += 1
                return key, cached[0]
            if pending := self._pending.get(key):
                self.shared += 1
                break
            if self._admitted[work.lane] < self.max_pending:
                self.misses += 1
                self._admitted[work.lane] += 1
                context = self.renderer.execution_context()
                pending = asyncio.create_task(self._execute(key, work), name=f"prepare-{type(work).__name__}",
                                              context=context)
                self._pending[key] = pending

                def finished(completed, lane=work.lane):
                    self._pending.pop(key, None)
                    self._admitted[lane] -= 1
                    if not completed.cancelled():
                        completed.exception()
                    self._changed.set()

                pending.add_done_callback(finished, context=context)
                break
            self._changed.clear()
            await self._changed.wait()
        await self.renderer.wait_for_work(pending)
        result = pending.result()
        if self._abandoned(key):
            raise asyncio.CancelledError
        return key, result

    def _abandoned(self, key: WorkKey) -> bool:
        """The runtime closed, or the snapshot that scoped this work did."""
        return self._closed or key.scope.closed

    async def _deliver(self, key: WorkKey, result: PreparedValue[ResultT]) -> ResultT:
        """Validate at the final delivery boundary, offloading isolation only when needed."""
        if self._abandoned(key):
            raise asyncio.CancelledError
        copied = await result.deliver(self)
        if self._abandoned(key):
            raise asyncio.CancelledError
        return copied

    async def _execute(self, key: WorkKey, work: PreparationWork[ResultT]) -> PreparedValue[ResultT]:
        prepared, size, storage = await work.execute(self, key)
        storage.cache_result(self, key, prepared, size)
        return prepared

    def _retain_result(self, key: WorkKey, prepared: PreparedValue[object], size: int) -> None:
        if not self._abandoned(key) and size <= self.max_bytes:
            while self._ready and (len(self._ready) >= self.max_entries
                                   or self.retained_bytes + size > self.max_bytes):
                _, (_, old_size) = self._ready.popitem(last=False)
                self.retained_bytes -= old_size
            self._ready[key] = prepared, size
            self.retained_bytes += size

    async def aclose(self) -> None:
        self._closed = True
        self._changed.set()
        if self._shutdown is None:
            self._shutdown = asyncio.create_task(self._close(), name="preparation-shutdown",
                                                 context=self.renderer.execution_context())
        await self.renderer.wait_for_work(self._shutdown)
        self._shutdown.result()

    async def _close(self) -> None:
        if self._pending:
            await asyncio.gather(*tuple(self._pending.values()), return_exceptions=True)
        await self._thread_runner.aclose()
        self._ready.clear()
        self.retained_bytes = 0
        await self.renderer.aclose()
