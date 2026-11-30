"""The thread-subclass settings a view's agent settings show beside its scope chain.

A DM tab is a `Thread` object: its settings are the config dataclass its `Thread` subclass
declares (`NativeThread` -> `ThreadSettings`, `ExternalThread` -> `CliInboxSettings`). The
view's `SessionIdentity` answers which layer it has from the thread Core registers for it;
a view of no thread has none.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from agent_comms.registry.threads import Thread
from objectstate import ObjectState


class ThreadLayerBuilder(ABC):
    """The settings chain a layer joins: it builds one thread class's settings states."""

    @abstractmethod
    def thread_states(self, thread_class: type[Thread]) -> Sequence[ObjectState]: ...


class ThreadSettingsLayer(ABC):
    """The thread-subclass settings beside a view's scope chain."""

    @abstractmethod
    def thread_states(self, chain: ThreadLayerBuilder) -> Sequence[ObjectState]: ...

    @property
    @abstractmethod
    def title_suffix(self) -> str: ...


@dataclass(frozen=True)
class NoThreadLayer(ThreadSettingsLayer):
    """A view of no thread (the welcome, a channel, an opening view): scopes only."""

    def thread_states(self, chain: ThreadLayerBuilder) -> Sequence[ObjectState]:
        return ()

    @property
    def title_suffix(self) -> str:
        return ""


@dataclass(frozen=True)
class ThreadLayer(ThreadSettingsLayer):
    """A DM tab's thread: the settings its `Thread` subclass declares."""

    thread_class: type[Thread]

    def thread_states(self, chain: ThreadLayerBuilder) -> Sequence[ObjectState]:
        return chain.thread_states(self.thread_class)

    @property
    def title_suffix(self) -> str:
        return f" ({self.thread_class.tab_kind_label})"
