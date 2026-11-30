"""In-flight NotificationsObserved answers must update overlapping visible references."""

from __future__ import annotations

from types import SimpleNamespace

from agent_comms.messaging.frozen_recipient import FrozenRecipient
from agent_comms.messaging.message_notification import MessageNotification
from agent_comms.messaging.message_reference import MessageReference
from agent_comms.messaging.notification_progress import SendingProgress
from agent_comms.messaging.notification_reads import LiveNotificationRead
from agent_comms.ui_model.observation import (
    NotificationsObserved,
    ReadNotifications,
    WireRevision,
)

from toad.client.connection import CoordinationAccess
from toad.client.notification_status import CheckedNotifications, UncheckedNotifications


class _FakeView:
    def __init__(self) -> None:
        self.observed: list[dict[tuple[int, str], tuple[MessageNotification, ...]]] = []

    def notifications_observed(self, outcomes) -> None:
        self.observed.append(dict(outcomes))


def test_inflight_notifications_observed_delivers_overlapping_keys_when_visible_set_grows() -> None:
    access = object.__new__(CoordinationAccess)
    access.notification_views = {}
    access.notification_known = {}

    ref_a = MessageReference(12540, "eb1d080eb24c")
    ref_b = MessageReference(12545, "ccbc8b715527")
    ref_c = MessageReference(12546, "000000000001")

    old_req = ReadNotifications("/tmp/bus", LiveNotificationRead((ref_a, ref_b)))
    new_req = ReadNotifications("/tmp/bus", LiveNotificationRead((ref_a, ref_b, ref_c)))
    view = _FakeView()
    access.notification_views[view] = new_req

    receipt_b = (MessageNotification(FrozenRecipient("comms-a", "comms-a"), "user", SendingProgress(0)),)
    outcomes = {(ref_b.seq, ref_b.message_id): receipt_b}

    # Before the fix, exact request equality dropped old_req completely, leaving ref_b on Checking.
    access.notifications_observed(
        NotificationsObserved(WireRevision.empty(), old_req, outcomes),
        SimpleNamespace(),
    )

    assert len(view.observed) == 1
    assert view.observed[0] == {(ref_b.seq, ref_b.message_id): receipt_b}
    status_b = access.notification_status(new_req, (ref_b,))
    assert isinstance(status_b, CheckedNotifications)
    status_c = access.notification_status(new_req, (ref_c,))
    assert isinstance(status_c, UncheckedNotifications)
