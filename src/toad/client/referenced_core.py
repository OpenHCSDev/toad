"""A Core a UI reads at one root, with the registry and display destinations it serves."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from agent_comms.messaging.display_references import CurrentDisplayReferences
from agent_comms.presentation import WireRevision
from agent_comms.registry.registry_document import RegistrySnapshot
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.sidebar import (
    CommsReferenceNamesTool,
    CommsRegistrySliceTool,
    CommsRegistryTool,
    CommsWireRevisionTool,
)
from agent_comms.ui_model.sidebar import ChannelRowModel


class RegistryRead(ABC):
    """How a navigation read obtains its bounded registry snapshot: live from Core or already
    fetched during target resolution."""

    @abstractmethod
    def snapshot(self, source: ReferencedCore, names: tuple[str, ...]) -> RegistrySnapshot: ...


class LiveRegistryRead(RegistryRead):
    """Read the needed thread slice directly from Core."""

    def snapshot(self, source: ReferencedCore, names: tuple[str, ...]) -> RegistrySnapshot:
        return source.registry_for(*names)


LIVE_REGISTRY_READ = LiveRegistryRead()


@dataclass(frozen=True)
class PrefetchedRegistryRead(RegistryRead):
    """Reuse a registry slice already fetched for the same opening."""

    prefetched: RegistrySnapshot

    def snapshot(self, source: ReferencedCore, names: tuple[str, ...]) -> RegistrySnapshot:
        return self.prefetched


class ReferencedCore(ABC):
    """Where this UI's Core requests go and the root that Core serves. An observation and a
    conversation's page source are both one."""

    core: CoreAccess
    root: Path

    def registry(self) -> RegistrySnapshot:
        """Core's thread registry: names, renames and recorded threads resolve against it."""
        return self.core.call(CommsRegistryTool())

    def registry_for(self, *names: str) -> RegistrySnapshot:
        """The registry facts a caller reading ``names`` needs: their rows, aliases, statuses
        and owner generations, beside the fields every thread shares, not every thread's rows."""
        return self.core.call(CommsRegistrySliceTool(threads=names))

    def listed_channel(self, name: str) -> ChannelRowModel | None:
        """A listed channel already known from the live sidebar observation, or None."""
        return None

    def canonical_viewer(self, name: str) -> str:
        """Canonical name for the viewing user thread."""
        return self.registry_for(name).canonical_name(name)

    def viewer_incarnation(self, name: str) -> ThreadIncarnation:
        """Incarnation of the viewing user thread."""
        return self.registry_for(name).require(name).incarnation

    def references(self) -> CurrentDisplayReferences:
        """The destinations Core's registry names, keyed by the root it serves."""
        return self.core.call(CommsReferenceNamesTool()).references(str(self.root))

    def wire_revision(self) -> WireRevision:
        """What every wire view at this root derives from."""
        return self.core.call(CommsWireRevisionTool())
