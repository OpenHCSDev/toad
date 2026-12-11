"""Core's notification answers for the bus messages a history draws.

Every frontend's history subscribes for the messages it shows and redraws their status rows
from what Core answers; the frontend says where its rows are and how its work runs.
"""

import asyncio
import time
from abc import abstractmethod
from collections.abc import Awaitable, Iterable, Iterator
from dataclasses import replace
from functools import partial
from itertools import chain
from typing import ClassVar

from agent_comms.messaging.message_reference import MessageReference
from agent_comms.messaging.notification_reads import LiveNotificationRead
from agent_comms.messaging.read_basis import DisplayIdentity, NoDisplaySelection
from agent_comms.ui_model.observation import ReadNotifications

from toad.client.application import ClientApplication
from toad.client.fragment_parts import Shown
from toad.client.fragments import HistoryFragment
from toad.client.notification_status import CheckedNotifications, MessageQueueEntry, UnavailableNotifications
from toad.client.subscribers import NotificationSubscriber
from toad.no_worker import NO_TASK, NoTask, UnitTask


class HistoryNotifications(NotificationSubscriber):
    """Visible history rows subscribe to Core; paging never decides when outcomes changed."""

    notification_operation = LiveNotificationRead
    app: ClientApplication

    # What the frontend supplies

    @abstractmethod
    def notification_targets(self) -> tuple[SourceNotifications, ...]:
        """The histories drawn in this view right now."""

    @property
    @abstractmethod
    def can_draw_on_screen(self) -> bool: ...

    @property
    @abstractmethod
    def notification_root(self) -> str:
        """The bus root the view's messages are read from."""

    @abstractmethod
    def report_queue_evidence(self) -> None:
        """The visible messages' notifications changed: whatever shows queue evidence reads them again."""

    @abstractmethod
    def run_notification_work(self, work: Awaitable[None]) -> None:
        """Run `work`, replacing the notification work still running."""

    @abstractmethod
    def check_notifications_after_refresh(self) -> None:
        """Check notifications once the rows just published are drawn."""

    # Core feedback for every visible bus message, native or wire.

    checked_references: tuple[MessageReference, ...] | None = None
    """The visible messages the last check asked about. A check runs on every scrolled frame;
    while the same messages are visible and no rows were published since, the read it would
    build is the one already shown, so it is not built again."""

    age_work: UnitTask | NoTask = NO_TASK
    """The view owns its age clock and cancels it when hidden or detached."""

    age_wake: ClassVar[float] = 60.0
    """The longest the age loop sleeps, so a newly drawn header is worded within a minute."""

    def keep_ages(self) -> None:
        if self.can_draw_on_screen and self.age_work.done():
            self.age_work = asyncio.create_task(self._keep_ages())

    def stop_history_notifications(self) -> None:
        """Retire the view's age clock and Core subscription together."""
        self.age_work.cancel()
        self.age_work = NO_TASK
        self.app.coordination_access.stop_notifications(self)

    async def _keep_ages(self) -> None:
        """Sleep until the soonest drawn header's wording goes stale, then redraw just the
        fragments whose wording changed, through the same path Core's delivery answers take."""
        while self.can_draw_on_screen:
            soonest = min((target.age_changes_at() for target in self.notification_targets()),
                          default=float("inf"))
            await asyncio.sleep(min(self.age_wake, max(0.0, soonest - time.time())) + 0.05)
            if not self.can_draw_on_screen:
                return
            now = time.time()
            for target in self.notification_targets():
                if changes := target.aged(now):
                    await target._show(changes)

    def check_notifications(self) -> None:
        self.keep_ages()
        fragments = self.notification_targets() if self.can_draw_on_screen else ()
        references = tuple(dict.fromkeys(
            reference for fragment in fragments for reference in fragment.notification_references))
        # The connection still showing a read for this view is checked too: a hide stops the
        # read without passing through here.
        if (references == self.checked_references
                and self.app.coordination_access.shows_notifications(self) == bool(references)):
            return
        self.checked_references = references
        if self.subscribe_notifications(references):
            # Only a changed set of visible messages changes the queue evidence.
            self.report_queue_evidence()

    def notification_read(self, references: Iterable[MessageReference]) -> ReadNotifications:
        return self.notification_read_for_root(references, self.notification_root)

    def notification_read_for_root(self, references: Iterable[MessageReference], root: str) -> ReadNotifications:
        references = tuple(references)
        wanted = frozenset(references)
        display = next((target.notification_identity_for(wanted)
                        for target in self.notification_targets()
                        if wanted.intersection(target.notification_references)), NoDisplaySelection())
        return ReadNotifications(root, self.notification_operation(references), display=display)

    def subscribe_notifications(self, references) -> bool:
        """Whether the read this view shows changed."""
        access = self.app.coordination_access
        if references:
            return access.show_notifications(self, self.notification_read(references))
        return access.stop_notifications(self)

    def notifications_observed(self, results) -> None:
        if not self.can_draw_on_screen:
            self.stop_history_notifications()
            return
        self.run_notification_work(self._show_notifications(results))

    async def _show_notifications(self, results):
        changed = False
        for target in self.notification_targets():
            if await target.show_notifications(results):
                changed = True
        if changed:
            self.report_queue_evidence()

    def notifications_failed(self, failure: Exception) -> None:
        if self.can_draw_on_screen:
            self.run_notification_work(self._show_notification_error(UnavailableNotifications(str(failure))))

    async def _show_notification_error(self, status):
        for target in self.notification_targets():
            await target.show_notification_status(status)
        self.report_queue_evidence()

    def notifications_reload(self) -> None:
        """Core answered this read's display cut is gone: its page is read again, and the
        rows it draws carry the fresh cut the next read asks with."""
        if self.can_draw_on_screen:
            self.run_notification_work(self._reload_notification_sources())

    def rebind_notifications(self) -> None:
        """Core's observation attached anew (reconnect, restart, or mobile resume): drop the
        old read key and re-subscribe the visible messages on the new observation."""
        self.checked_references = None
        if self.can_draw_on_screen:
            self.check_notifications_after_refresh()

    async def _reload_notification_sources(self):
        for target in self.notification_targets():
            await target.reload_notification_source()


class OneHistoryNotifications(HistoryNotifications):
    """A view that draws one history, its `message_history`, read from the app's bus: that
    history is the one target, and it is on screen when it can draw."""

    def notification_targets(self) -> tuple[SourceNotifications, ...]:
        return (self.message_history,)

    @property
    def can_draw_on_screen(self) -> bool:
        return self.message_history.can_draw_on_screen

    @property
    def notification_root(self) -> str:
        return self.coordination_root or str(self.app.source().root)

    def subscribe_notifications(self, references) -> bool:
        """Route through the current `Observation` so a disconnected or closed observation
        reports its failure cleanly instead of raising from `self.app.source().core`."""
        access = self.app.coordination_access
        if references:
            return access.observation.observed().subscribe_notifications(
                self, partial(self.notification_read_for_root, references))
        return access.stop_notifications(self)


class SourceNotifications:
    notification_view: HistoryNotifications

    @abstractmethod
    def visible_fragments(self) -> tuple[HistoryFragment, ...]:
        """The fragments on screen; each history (`LineHistory`, `QtConversationHistory`) says."""

    @abstractmethod
    def _show(self, changes: list[tuple[HistoryFragment, Shown]]) -> Awaitable[None]:
        """Draw each fragment as it is now shown."""

    def queue_entries(self) -> Iterable[MessageQueueEntry]:
        for fragment in self.visible_fragments():
            yield from fragment.queue_entries()

    def age_changes_at(self) -> float:
        """When the soonest age a header on screen says goes stale."""
        return min((fragment.age_changes_at for fragment in self.visible_fragments()), default=float("inf"))

    def aged(self, now: float) -> list[tuple[HistoryFragment, Shown]]:
        """The fragments on screen whose header age is stale at `now`, worded again at `now`."""
        return [(fragment, replace(fragment.shown, read_at=now))
                for fragment in self.visible_fragments() if fragment.age_changes_at <= now]

    def notification_identity_for(self, references: frozenset[MessageReference]) -> DisplayIdentity | NoDisplaySelection:
        """Use the visible BUS fragments' construction-time display identity."""
        return next((fragment.notification_identity
                     for fragment in reversed(tuple(self.visible_fragments()))
                     if references.intersection(fragment.notification_references)), NoDisplaySelection())

    def rows_published(self) -> None:
        super().rows_published()
        # Published rows can carry a fresh display cut for the same messages: read anew.
        self.notification_view.checked_references = None
        self.notification_view.check_notifications_after_refresh()

    @property
    def notifications_deferred(self) -> bool:
        """Defer notification re-subscription while the window is actively scrolling."""
        return self.window.scroll_in_motion

    def prepare_viewport(self) -> None:
        super().prepare_viewport()
        if not self.notifications_deferred:
            self.notification_view.check_notifications()

    def check_visible_notifications(self) -> None:
        self.notification_view.check_notifications_after_refresh()

    @property
    def notification_references(self):
        """The messages on screen, watched, and each loaded one not answered yet: a page's
        messages are asked about as it arrives, so the reader scrolls onto their answers
        instead of waiting for them once the scroll rests (2026-11-30)."""
        return tuple(dict.fromkeys(
            reference for fragment in chain(self.visible_fragments(), self.unanswered_fragments())
            for reference in fragment.notification_references))

    def unanswered_fragments(self) -> Iterator[HistoryFragment]:
        return (fragment for fragment in self.fragments_in_range
                if fragment.notification_references and fragment.shown.status.asked_ahead)

    async def show_notifications(self, results) -> bool:
        changes = [
            (fragment, replace(fragment.shown, status=status))
            for fragment in self.fragments_in_range
            for status in CheckedNotifications.for_references(fragment.notification_references, results)
            if fragment.shown.status != status
        ]
        if not changes:
            return False
        await self._show(changes)
        return True

    async def show_notification_status(self, status):
        await self._show([(fragment, replace(fragment.shown, status=fragment.shown.status.failed(status)))
                         for fragment in self.visible_fragments() if fragment.notification_references])

    def retire_source(self, *, parked: bool = False):
        retired = super().retire_source(parked=parked)
        self.notification_view.check_notifications()
        return retired

    async def close_source_reader(self) -> None:
        await super().close_source_reader()
        # A closing reader leaves its subscriptions; no live view shows queue evidence for it.
        self.notification_view.subscribe_notifications(())
