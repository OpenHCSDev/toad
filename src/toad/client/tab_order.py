"""One owner for logical open order and visited-tab navigation."""

import asyncio
from collections.abc import Callable, Collection, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass

from agent_comms.execution.child_process import join_retirement

from toad.core.events import TabHistoryChanged
from toad.client.db import DB, TabScope
from toad.client.tab_identity import TabIdentity
from toad.core.link_context_changed import CoreEventStream
from toad.no_worker import UnitTask


@dataclass(frozen=True, slots=True)
class TabHistoryNeighbor:
    """One adjacent stop in visit history and how many further stops lie beyond it."""

    identity: TabIdentity
    beyond: int


@dataclass(frozen=True, slots=True)
class TabHistoryPosition:
    """Immediate past and future stops around the active visit cursor."""

    previous: TabHistoryNeighbor | None = None
    next: TabHistoryNeighbor | None = None

    def previous_in(self, titles: Mapping[str, str]) -> tuple[str, int] | None:
        if self.previous is None:
            return None
        title = titles.get(self.previous.identity.mode_name)
        return (title, self.previous.beyond) if title else None

    def next_in(self, titles: Mapping[str, str]) -> tuple[str, int] | None:
        if self.next is None:
            return None
        title = titles.get(self.next.identity.mode_name)
        return (title, self.next.beyond) if title else None


class TabOrder:
    def __init__(
        self, focus: Callable[[TabIdentity], object], home: str, db: DB,
        scopes: Callable[[], tuple[TabScope, ...]],
    ) -> None:
        # What is shown while no tab is open.
        self.home = home
        self._db = db
        # The Core this app is connected to owns these tabs; others' rows stay untouched.
        # Read from the connection each time, so a bus switch moves the roster with it.
        self._scopes = scopes
        self._open: list[TabIdentity] = []
        self._write_lock = asyncio.Lock()
        self._pending_roster: tuple[tuple[TabScope, ...], tuple[TabIdentity, ...]] | None = None
        self._persist_task: UnitTask | None = None
        self._visits: list[TabIdentity] = []
        self._cursor = -1
        self._focus = focus
        self.events = CoreEventStream(self)

    async def load(self) -> tuple[TabIdentity, ...]:
        """The roster the connected Core saved; visits of any earlier roster are dropped."""
        await self.flush()
        async with self._write_lock:
            self._open = [row.identity for row in await self._db.tab_list(self.scopes)]
            self._visits, self._cursor = [], -1
            self.events.publish(TabHistoryChanged())
            return self.names

    def _schedule_persist(self, scopes: tuple[TabScope, ...], names: tuple[TabIdentity, ...]) -> None:
        """Coalesce SQLite roster writes off the tab-open critical path while serializing them."""
        self._pending_roster = (scopes, names)
        if self._persist_task is None or self._persist_task.done():
            self._persist_task = asyncio.create_task(self._drain_persist(), name="tab-order-persist")

    async def _drain_persist(self) -> None:
        while self._pending_roster is not None:
            scopes, names = self._pending_roster
            self._pending_roster = None
            async with self._write_lock:
                await join_retirement(asyncio.create_task(self._db.tab_roster(scopes, names)))

    async def flush(self) -> None:
        """Wait for any queued roster persistence to reach SQLite."""
        while self._persist_task is not None:
            task = self._persist_task
            await join_retirement(task)
            if self._persist_task is task and self._pending_roster is None:
                self._persist_task = None
                return

    def flush_sync(self) -> None:
        """Persist any pending roster synchronously before platform suspension (`onStop`)."""
        pending = self._pending_roster
        if pending is None:
            return
        self._pending_roster = None
        scopes, names = pending
        self._db.tab_roster_sync(scopes, names)

    @asynccontextmanager
    async def editing(self):
        before = self.names
        yield
        if self.names != before:
            self._schedule_persist(self.scopes, self.names)

    def __contains__(self, mode: TabIdentity | None) -> bool:
        return mode in self._open

    @property
    def scopes(self) -> tuple[TabScope, ...]:
        """The saved tabs this app's Core owns."""
        return self._scopes()

    @property
    def names(self) -> tuple[TabIdentity, ...]:
        return tuple(self._open)

    @property
    def recent(self) -> tuple[TabIdentity, ...]:
        """Visited sources first, derived from the existing navigation history."""
        return tuple(dict.fromkeys((*reversed(self._visits[:self._cursor + 1]), *self.names)))

    async def open(self, mode: TabIdentity, *, after: TabIdentity | None = None) -> None:
        async with self.editing():
            if mode not in self:
                insertion = self._open.index(after) + 1 if after in self else len(self._open)
                self._open.insert(insertion, mode)

    async def open_many(self, modes: Collection[TabIdentity]) -> None:
        """Append any missing identities in one roster write instead of N serial SQLite commits."""
        async with self.editing():
            opened = set(self._open)
            for mode in modes:
                if mode not in opened:
                    self._open.append(mode)
                    opened.add(mode)

    def project[T](self, values: Mapping[TabIdentity, T]) -> tuple[T, ...]:
        return tuple(values[mode] for mode in self.names if mode in values)

    async def move(self, identity: TabIdentity, direction: int) -> None:
        """Move the original tab one position without changing visit history."""
        async with self.editing():
            if identity not in self:
                return
            index = self._open.index(identity)
            destination = index + direction
            if 0 <= destination < len(self._open):
                self._open.insert(destination, self._open.pop(index))

    def previous(
        self, current: TabIdentity, *, eligible: Collection[TabIdentity] | None = None
    ) -> str:
        """The previous tab's mode, or home when the roster is empty."""
        opened = self.names
        if not opened:
            return self.home
        eligible_modes = frozenset(opened if eligible is None else eligible)
        candidates = dict.fromkeys(
            mode for mode in opened if mode != current and mode in eligible_modes
        )
        current_is_open = current in self
        preceding = (
            opened[: opened.index(current)] if current_is_open else opened
        )
        return next(
            (mode for mode in reversed(preceding) if mode in candidates),
            next(iter(candidates), current if current_is_open else opened[-1]),
        ).mode_name

    def history_target(self, direction: int) -> tuple[int, TabIdentity] | None:
        index = self._cursor + direction
        if 0 <= index < len(self._visits):
            return index, self._visits[index]
        return None

    def history_position(self, mode_name: str) -> TabHistoryPosition:
        """Immediate past and future stops around `mode_name` when it sits at the cursor."""
        if not (0 <= self._cursor < len(self._visits)):
            return TabHistoryPosition()
        if self._visits[self._cursor].mode_name != mode_name:
            return TabHistoryPosition()
        previous = (
            TabHistoryNeighbor(self._visits[self._cursor - 1], self._cursor - 1)
            if self._cursor > 0
            else None
        )
        following = (
            TabHistoryNeighbor(self._visits[self._cursor + 1], len(self._visits) - self._cursor - 2)
            if self._cursor + 1 < len(self._visits)
            else None
        )
        return TabHistoryPosition(previous, following)

    def navigate(self, direction: int) -> None:
        """The cursor moves when the step is taken: a switch runs over several frames, and
        a second step taken meanwhile counts from this one, not from where it started."""
        if target := self.history_target(direction):
            index, mode = target
            switching = mode != self._visits[self._cursor]
            self._cursor = index
            self.events.publish(TabHistoryChanged())
            if switching:
                self._focus(mode)

    def came_from(self, current: TabIdentity) -> str:
        """The tab selected before ``current``: the newest other visit, then the open tabs;
        with no other tab, back stays where it is, and with none open it goes home."""
        return next(
            (mode.mode_name for mode in self.recent if mode != current),
            current.mode_name if current in self else self.home,
        )

    def record_visit(self, mode: TabIdentity) -> None:
        """A new visit: it drops the steps ahead of the cursor and becomes the newest."""
        if mode not in self:
            return
        if 0 <= self._cursor < len(self._visits) and self._visits[self._cursor] == mode:
            return
        del self._visits[self._cursor + 1 :]
        self._visits.append(mode)
        self._cursor = len(self._visits) - 1
        self.events.publish(TabHistoryChanged())

    async def close(self, modes: Collection[TabIdentity]) -> None:
        async with self.editing():
            closed = frozenset(modes)
            self._open[:] = (identity for identity in self._open if identity not in closed)
        opened = frozenset(self._open)
        retained: list[TabIdentity] = []
        cursor = -1
        for index, mode in enumerate(self._visits):
            if mode in opened:
                if not retained or retained[-1] != mode:
                    retained.append(mode)
                if index <= self._cursor:
                    cursor = len(retained) - 1
        if retained != self._visits or cursor != self._cursor:
            self._visits, self._cursor = retained, cursor
            self.events.publish(TabHistoryChanged())
