"""Native provider login uses Core's verified invocation and the existing PTY owner."""
from __future__ import annotations

from collections.abc import Mapping
import shlex

from agent_comms.execution.login import LoginInvocation
from toad.terminal_execution import Command


class NativeProviderLoginCommand(Command):
    """Login's stripped environment is complete; never restore the launching thread's state."""

    @classmethod
    def prepare(cls, cwd: str) -> NativeProviderLoginCommand:
        invocation = LoginInvocation.prepare()
        return cls(shlex.join(invocation.command), invocation.env, cwd, shell="/bin/sh")

    def environment(self) -> Mapping[str, str]:
        return self.env
