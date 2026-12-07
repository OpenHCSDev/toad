"""A thread sidebar's relationship reads: a capability of anything that holds a Core."""

from agent_comms.display_order import ThreadSort
from agent_comms.registry.relationships import ThreadCommsSnapshot
from agent_comms.registry.relationships import SortableRelationshipGroup
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.commands import CommsShadowTool, CommsThreadsTool, ShadowToggled
from agent_comms.transport.tools.sidebar import (
    CommsSetRelationshipOrderTool,
    CommsThreadRelationshipsTool,
)


class RelationshipReads:
    """Relationship reads, ordering, and shadow watches through this holder's Core, locally or remotely alike."""

    core: CoreAccess

    def relationships(self, owner: str) -> ThreadCommsSnapshot:
        return self.core.call(CommsThreadRelationshipsTool(owner=owner))

    def set_relationship_order(self, owner: str, group: type[SortableRelationshipGroup],
                               order: type[ThreadSort]) -> type[ThreadSort]:
        return self.core.call(CommsSetRelationshipOrderTool(owner=owner, group=group, order=order)).order

    def set_shadow(self, watcher: str, target: str, enabled: bool) -> ShadowToggled:
        return self.core.call(CommsShadowTool(target=target, enabled=enabled, watcher=watcher))

    def shadow_candidates(self, owner: str) -> tuple[str, ...]:
        listing = self.core.call(CommsThreadsTool())
        return tuple(sorted(
            record.thread.name
            for record in listing.threads
            if record.thread.role.executor(record.thread) and record.thread.name != owner
        ))
