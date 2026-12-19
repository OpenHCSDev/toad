"""Provider login presentation without a terminal-widget dependency."""

from __future__ import annotations

from abc import abstractmethod
from functools import partial

from agent_comms.execution.login import LoginInvocation
from agent_comms.execution.provider_account import (
    DEFAULT_PROVIDER_ACCOUNT,
    LoginAction,
    ProviderAccount,
    SignInAction,
)
from agent_comms.transport.remote_core import ConnectorClient
from agent_comms.transport.terminal_opening import ProviderLoginOpening
from agent_comms.transport.terminal_wire import TerminalGeometry
from live_surfaces.terminal import ansi
from toad.client.host import CommsHost
from toad.client.terminal_output import RemoteTerminalOutput
from toad.terminal_execution import TerminalExecution, TerminalOutput


class ProviderLoginPresentation:
    """Native presentations of the connection's local or hosted provider login."""

    @property
    @abstractmethod
    def login_host(self) -> CommsHost: ...

    async def run_provider_login(
        self,
        *,
        provider: str = "",
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = SignInAction.declared_name,
    ) -> int:
        action_cls = LoginAction.member_named(action or SignInAction.declared_name)
        invocation = await self.login_host.preparation.run_thread(partial(
            LoginInvocation.prepare, provider, account=account, action=action_cls,
        ))
        return await self.present_provider_login(TerminalExecution(invocation))

    @abstractmethod
    async def present_provider_login(self, execution: TerminalOutput) -> int: ...

    async def run_remote_provider_login(
        self,
        connector: ConnectorClient,
        *,
        provider: str = "",
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = SignInAction.declared_name,
    ) -> int:
        geometry = TerminalGeometry(ansi.TerminalState.DEFAULT_WIDTH, ansi.TerminalState.DEFAULT_HEIGHT)
        opening = ProviderLoginOpening(provider, geometry=geometry, account=account, action=action)
        execution = RemoteTerminalOutput(
            connector.native_terminal(opening), width=geometry.width, height=geometry.height,
        )
        try:
            return await self.present_provider_login(execution)
        finally:
            await execution.close()
