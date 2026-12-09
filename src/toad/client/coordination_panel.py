"""The Comms panel's head, toolkit-neutral: which bus, which thread and what runs it.

The head shows the bound thread's own answer from Core (`CoordinationChangedUpdate`): what
runs it and how it is connected — a native backend and its owner, or a CLI inbox's harness,
the model its bridge saw, the bridge process, the CLI's version, session and directory.
Textual's `CoordinationStatus` and Qt's `QtCoordinationStatus` (the heads of each frontend's
Comms panel) both render the same `CoordinationStateReport`, so its facts are decoded once.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Awaitable
from dataclasses import dataclass
from functools import partial

from agent_comms.coordination.errors import CoordinationReadUnavailable, ReadAgain
from agent_comms.errors import UnregisteredThreadError
from agent_comms.execution.acp_extension import CoordinationChangedUpdate
from agent_comms.transport.tools.sidebar import CommsThreadConfigurationTool

from toad.thread_identity import SessionIdentity


@dataclass(frozen=True)
class CoordinationStateReport:
    """One snapshot of the wire, the bound thread and what runs it."""

    wire_root: str
    thread_name: str
    runtime: str
    details: tuple[str, ...] = ()

    @classmethod
    def unread(cls, identity: SessionIdentity) -> CoordinationStateReport:
        """What the head shows before Core answers for the thread."""
        return cls(identity.display_root(), identity.display_thread(), "Reading the thread…")

    @classmethod
    def answered(
        cls, identity: SessionIdentity, configuration: CoordinationChangedUpdate,
    ) -> CoordinationStateReport:
        return cls(
            identity.display_root(), identity.display_thread(),
            configuration.connection.summary(), configuration.connection_lines(),
        )

    def wire_line(self) -> tuple[str, str, str]:
        """The first line's label, bus root and persistence note; Textual colours the last two."""
        return "Wire: ", self.wire_root, " · persistent"

    def detail_lines(self) -> str:
        """The lines under the wire: the thread, then what runs it."""
        return f"Thread: {self.thread_name}\n{self.runtime}"

    def summary_text(self) -> str:
        """The plain three-line summary both frontends read; Qt draws it as it is."""
        return "".join(self.wire_line()) + "\n" + self.detail_lines()

    def tooltip_text(self) -> str:
        """The full-detail tooltip; identical on every frontend, so it lives here."""
        return "\n".join((
            "Messages and threads live on the bus and outlast this window.",
            "",
            *self.details,
        ))


async def read_coordination_state(identity: SessionIdentity, access) -> CoordinationStateReport:
    """Core's answer for the identity's thread, read off the frontend's loop; a view with no
    thread has nothing to read."""
    return await identity.navigation_target(
        partial(_answered, identity, access), partial(_no_thread, identity))


async def _answered(identity: SessionIdentity, access, thread: str) -> CoordinationStateReport:
    configuration = await access.preparation.run_thread(
        lambda: access.open_current().core.call(CommsThreadConfigurationTool(thread=thread)))
    return CoordinationStateReport.answered(identity, configuration)


async def _no_thread(identity: SessionIdentity) -> CoordinationStateReport:
    return CoordinationStateReport(identity.display_root(), identity.display_thread(), "No thread")


class CoordinationStatusView:
    """The Comms panel's head as a frontend draws it: Textual's `CoordinationStatus` and Qt's
    `QtCoordinationStatus` both inherit this. A new thread identity shows its names at once,
    then the thread's answer from Core when it arrives."""

    def identity_changed(self, identity: SessionIdentity) -> None:
        self.show_report(CoordinationStateReport.unread(identity))
        self.start_read(self.read_and_show(identity))

    async def read_and_show(self, identity: SessionIdentity) -> None:
        try:
            report = await read_coordination_state(identity, self.coordination_access)
        except (CoordinationReadUnavailable, ReadAgain, UnregisteredThreadError) as error:
            report = CoordinationStateReport(
                identity.display_root(), identity.display_thread(), f"Core has not answered: {error}")
        self.show_report(report)

    @property
    def coordination_access(self):
        """The app's Core access; both heads hold their app as ``self.app``."""
        return self.app.coordination_access

    @abstractmethod
    def start_read(self, read: Awaitable[None]) -> None:
        """Run ``read`` on this frontend's loop, replacing an earlier one."""

    @abstractmethod
    def show_report(self, report: CoordinationStateReport) -> None:
        """Draw the report's lines and tooltip."""
