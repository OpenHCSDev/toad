"""ACP session disposition states, kept free of `acp.schema` so client views import no SDK."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from agent_comms.execution.owner_protocol import IncompatibleOwner
from agent_comms.nominal.declared_family import DeclaredFamily
from agent_comms.registry.thread_presentation import SessionDisconnected

from toad.core.events import AgentFail


class SessionDisposition(DeclaredFamily, affix="SessionDisposition"):
    accepts_updates = False
    unready_line: ClassVar[str] = "No agent is connected to this tab. Your draft is kept."

    def close(self, agent):
        return self

    async def close_on_detach(self, process, session) -> None:
        """Close this session on a shared process when leaving it while others remain."""
        if process.retirement is None and len(process.sessions) > 1:
            task = asyncio.create_task(process.rpc.close_session(session.agent.session_id))
            session.responses.add(task)
            task.add_done_callback(session.responses.discard)
            await task

    def present[T](self, ordinary: T, show: Callable[[SessionDisconnected], T]) -> T:
        """One session presentation, projected into a row or an input notice."""
        return ordinary

    @property
    def refusal_notice(self) -> str:
        """Explain this session's refusal without borrowing the thread's activity."""
        return self.present(self.unready_line, lambda status: status.notice)

    async def present_failure(self, failure: AgentFail, view) -> None:
        await failure.present(view)


class UnheldSessionDisposition(SessionDisposition, declared_name=None):
    """A disposition whose agent process holds no session to close on detach."""

    async def close_on_detach(self, process, session) -> None:
        pass


class UnopenedSessionDisposition(UnheldSessionDisposition):
    pass


class UnavailableSessionDisposition(SessionDisposition):
    status: SessionDisconnected

    def present[T](self, ordinary: T, show: Callable[[SessionDisconnected], T]) -> T:
        return show(self.status)


@dataclass(frozen=True)
class ActiveSessionDisposition(SessionDisposition):
    session: object
    accepts_updates = True
    unready_line = "Connecting to agent…"

    def close(self, agent):
        agent.controller.connection_closed()
        return ClosedSessionDisposition()


class ClosedSessionDisposition(UnavailableSessionDisposition):
    status = SessionDisconnected("Session closed. Your draft is kept.")


@dataclass(frozen=True)
class HistoryOnlySessionDisposition(UnavailableSessionDisposition, ActiveSessionDisposition):
    """The thread's owner runs another Core: its history is open, its input refused."""

    owner: IncompatibleOwner

    @property
    def status(self) -> SessionDisconnected:
        return SessionDisconnected(self.owner.line())


@dataclass(frozen=True)
class FailedSessionDisposition(UnavailableSessionDisposition):
    """The session's current terminal failure, retained by its lifecycle owner."""

    failure: AgentFail

    @property
    def status(self) -> SessionDisconnected:
        return SessionDisconnected(
            self.failure.message, details=tuple(self.failure.details.splitlines())
        )

    async def present_failure(self, failure: AgentFail, view) -> None:
        if failure is self.failure:
            await failure.present_session(view)
        else:
            await super().present_failure(failure, view)


class RefusedSessionDisposition(UnheldSessionDisposition, FailedSessionDisposition):
    """The agent process answered the handshake with an error; it holds no session."""
