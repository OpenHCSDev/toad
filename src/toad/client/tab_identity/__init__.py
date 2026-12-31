"""Durable tab identities; Textual names are a projection of the wire identity."""

from __future__ import annotations

from abc import ABC, abstractmethod
from functools import cached_property

from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.transport.tools.sidebar import CommsRetiredViewsTool
from metaclass_registry.declared_family import DeclaredFamily


class TabTargetGone(Exception):
    def __init__(self, identity: TabIdentity, reason: str) -> None:
        self.identity = identity
        self.reason = reason
        super().__init__(f"{identity}: {reason}")


class TabNotDrawnHere(LookupError):
    """This frontend declares no view for the tab's kind (Qt draws no file preview). The tab
    stays saved for a frontend that draws it; it is not a target that is gone."""

    def __init__(self, identity: TabIdentity) -> None:
        self.identity = identity
        super().__init__(f"No view in this frontend shows {identity}")


class TabRestoreBatch(ABC):
    """Shared prefetched bus lookups across a multi-tab workspace restore so reopening N saved
    tabs fires 1 `CommsRegistrySliceTool` + 1 `CommsRetiredViewsTool` instead of 2N+M RPCs."""

    @abstractmethod
    def snapshot_for(self, observed, name: str): ...

    @abstractmethod
    def retired_for(self, observed, participants: tuple[str, ...], channels: tuple[str, ...]): ...


class EmptyTabRestoreBatch(TabRestoreBatch):
    """Single-tab restore with no prefetched batch: queries the observed bus directly."""

    def snapshot_for(self, observed, name: str):
        return observed.registry_for(name)

    def retired_for(self, observed, participants: tuple[str, ...], channels: tuple[str, ...]):
        retired = observed.core.call(CommsRetiredViewsTool(
            threads=frozenset(participants),
            channels=frozenset(channels),
        ))
        return retired.threads, retired.channels


EMPTY_RESTORE_BATCH = EmptyTabRestoreBatch()


class PrefetchedTabRestoreBatch(TabRestoreBatch):
    """Batch populated once per `restored_tabs()` pass for all saved tabs on the observed bus."""

    def __init__(self, snapshot, retired_threads: frozenset[str], retired_channels: frozenset[str],
                 covered_threads: frozenset[str], covered_channels: frozenset[str]) -> None:
        self._snapshot = snapshot
        self._retired_threads = retired_threads
        self._retired_channels = retired_channels
        self._covered_threads = covered_threads
        self._covered_channels = covered_channels

    def snapshot_for(self, observed, name: str):
        if self._snapshot is not None:
            return self._snapshot
        return observed.registry_for(name)

    def retired_for(self, observed, participants: tuple[str, ...], channels: tuple[str, ...]):
        if (
            self._covered_threads.issuperset(participants)
            and self._covered_channels.issuperset(channels)
        ):
            return (
                frozenset(participants) & self._retired_threads,
                frozenset(channels) & self._retired_channels,
            )
        return EMPTY_RESTORE_BATCH.retired_for(observed, participants, channels)


class TabIdentity(DeclaredFamily, affix="Tab", discovery_package="toad.client.tab_identity"):
    @cached_property
    def mode_name(self) -> str:
        return f"{self.declared_name}-{FieldCodec.digest(self)}"

    def registry_names_for(self, root: str) -> tuple[str, ...]:
        """Thread names this saved tab needs from `CommsRegistrySliceTool` on ``root``."""
        return ()

    def retired_targets_for(self, observed: object, viewer: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """`(threads, channels)` this saved tab checks via `CommsRetiredViewsTool`."""
        return (), ()

    async def restore(self, navigation: object) -> object:
        """Restore logical membership, not a succession of visible conversations."""
        entry = navigation.get(self.mode_name)
        if entry is None:
            entry = await self.entry(navigation)
            await navigation.register(entry)
        return entry

    @abstractmethod
    async def entry(self, navigation: object, batch: TabRestoreBatch = EMPTY_RESTORE_BATCH) -> object: ...

    def declarations(self) -> tuple[object, ...]:
        """What this tab shows, most specific first: its kind and that kind's bases."""
        return type(self).__mro__


class SessionTabIdentity(TabIdentity):
    """An agent or mailbox tab: a session of its own."""

