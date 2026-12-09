from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import ClassVar

from agent_comms.coordination.errors import ReadAgain
from agent_comms.execution.child_process import RelayEnding
from agent_comms.transport.remote_core import ConnectorObserverClosed, ServiceFailed
from agent_comms.ui_model.observation import ObservationEnded
from metaclass_registry.mro_dispatch import MroDispatch, handles
from toad.client.host import CommsHost

from formbridge.operations import OperationKind

ROUTE_CHECK_SECONDS = 1.0


class FailureSurfaceTitle(ABC):
    """Optional error dialog title deciding whether a failure shows a notice or reports fatally."""

    @abstractmethod
    def _surface(self, error: Exception, app: CommsHost) -> None:
        ...

    @classmethod
    def from_optional(cls, value: str | None) -> FailureSurfaceTitle:
        return AbsentFailureSurfaceTitle() if value is None else HeldFailureSurfaceTitle(value)


@dataclass(frozen=True)
class AbsentFailureSurfaceTitle(FailureSurfaceTitle):
    """Absent `FailureSurfaceTitle` carrying no value."""

    def _surface(self, error: Exception, app: CommsHost) -> None:
        app.report_fatal(error)


@dataclass(frozen=True)
class HeldFailureSurfaceTitle(FailureSurfaceTitle):
    """Held `FailureSurfaceTitle` carrying its present value."""

    value: str

    def _surface(self, error: Exception, app: CommsHost) -> None:
        app.show_error(error, self.value)


class ObservationFailureReport(MroDispatch):
    """Route observation disconnects by failure kind: expected remote socket drops log
    quietly and auto-retry without popping an error toast; real Core service crashes
    (`ServiceFailed`) and unexpected observer deaths still surface through the host."""

    @handles(ConnectorObserverClosed)
    def connector_closed(
        self, error: ConnectorObserverClosed, app: CommsHost, title: str | None,
    ) -> object:
        self.dispatch_sync(error.ending, error, app, title)
        return self.DISCARD

    @handles(ServiceFailed)
    def service_failed(
        self, ending: ServiceFailed, error: Exception, app: CommsHost, title: str | None,
    ) -> object:
        self._surface(error, app, FailureSurfaceTitle.from_optional(title))
        return self.DISCARD

    @handles(RelayEnding)
    def transient_relay(
        self, ending: RelayEnding, error: Exception, app: CommsHost, title: str | None,
    ) -> object:
        app.log_error(str(error))
        return self.DISCARD

    @handles(OSError)
    def transient_io(self, error: OSError, app: CommsHost, title: str | None) -> object:
        app.log_error(str(error))
        return self.DISCARD

    @handles(Exception)
    def unexpected(self, error: Exception, app: CommsHost, title: str | None) -> object:
        self._surface(error, app, FailureSurfaceTitle.from_optional(title))
        return self.DISCARD

    @staticmethod
    def _surface(error: Exception, app: CommsHost, title: FailureSurfaceTitle) -> None:
        title._surface(error, app)


OBSERVATION_FAILURE_REPORT = ObservationFailureReport()


@dataclass(frozen=True)
class UnselectedRoute:
    """Route capture failed before a validated selection existed."""


@dataclass
class Backoff:
    """When something that failed may be tried again: each loss in a row doubles the wait,
    from FIRST up to LONGEST seconds, and recovering ends the run of losses."""

    FIRST: ClassVar[float] = 1.0
    LONGEST: ClassVar[float] = 30.0
    losses: int = 0
    due: float = 0.0

    def lost(self, now: float) -> None:
        self.losses += 1
        self.due = now + min(self.FIRST * 2 ** min(self.losses - 1, 16), self.LONGEST)

    def began(self) -> bool:
        """This loss started the outage: the one the reader is told about."""
        return self.losses == 1

    def waiting(self, now: float) -> bool:
        return now < self.due

    def recovered(self) -> None:
        self.losses, self.due = 0, 0.0


@dataclass
class ObservationRetry(Backoff):
    """When a lost observation may open again: one owner for the whole outage.

    The first result an opened observation receives ends the outage, so the next loss waits
    FIRST again. The route check (once a second) is what reopens. Until the retry is due,
    reads and interest changes see the failure instead of opening a new connection each,
    which made a Core that closes every observation flash ConnectorObserverClosed on every
    call.
    """

    # When the last result reached the UI (monotonic), so an outage can say how long the UI
    # had gone without one: a relay that ends because its reader took nothing for its write
    # deadline reads differently from a connector that went away.
    last_arrival: float | None = None

    def arrived(self, now: float) -> None:
        """A result reached the UI: the outage, if any, is over."""
        self.recovered()
        self.last_arrival = now

    def quiet_note(self, now: float) -> str:
        """How long before ``now`` the UI last received a result, for the outage's report."""
        if self.last_arrival is None:
            return "No observation result had reached the UI yet."
        return f"The last observation result reached the UI {now - self.last_arrival:.1f} s before this."


class UiGrantRenewal(OperationKind):
    """Renews the observed profile's UI grant and observes through the renewed one."""


class NotObserved(ReadAgain, ObservationEnded):
    """No bus is observed, so nothing was read: the read is asked again when one is. Why none is
    is the failed observation's own error, reported where the observation failed."""
