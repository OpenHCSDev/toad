"""Real async test for observation failure recovery."""

from __future__ import annotations

from types import SimpleNamespace


def test_failed_observation_notifications_do_not_crash_on_resume() -> None:
    """Backgrounding Android drops the WebSocket to `FailedObservation`; a `prepare_viewport`
    notification check arriving before reconnect reports the failure once instead of raising
    `ConnectorObserverClosed` out of `self.app.source().core`."""
    from types import SimpleNamespace
    from agent_comms.messaging.message_reference import MessageReference
    from agent_comms.messaging.read_basis import NoDisplaySelection
    from toad.client.connection import ClosedObservation, FailedObservation
    from toad.client.history_notifications import OneHistoryNotifications

    class FakeHistory:
        can_draw_on_screen = True
        notifications_deferred = False
        notification_references = (MessageReference(seq=1, message_id="1-abc"),)

        def notification_identity_for(self, wanted):
            return NoDisplaySelection()

    class FakeView(OneHistoryNotifications):
        def __init__(self, access):
            self.app = SimpleNamespace(coordination_access=access)
            self.message_history = FakeHistory()
            self.failures: list[Exception] = []

        def report_queue_evidence(self) -> None:
            pass

        def run_notification_work(self, work) -> None:
            pass

        def check_notifications_after_refresh(self) -> None:
            pass

        def notifications_failed(self, failure: Exception) -> None:
            self.failures.append(failure)

    error = RuntimeError("ConnectorObserverClosed: remote stream ended")
    access = SimpleNamespace(shows_notifications=lambda _view: False)
    failed = FailedObservation(error=error, selection=SimpleNamespace(), access=access)
    access.observation = failed
    view = FakeView(access)

    view.check_notifications()
    assert view.failures == [error]
    # Repeated viewport checks while still disconnected do not spam notifications_failed.
    view.check_notifications()
    assert view.failures == [error]

    # ClosedObservation silently ignores notification checks during shutdown.
    access.observation = ClosedObservation(access=access)
    view.check_notifications()
    assert view.failures == [error]
