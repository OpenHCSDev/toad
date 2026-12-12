"""Resolve a sidebar's declared thread without following a reused name."""

from agent_comms.messaging.display_references import ThreadReferenceReader
from toad.thread_identity import LocalThreadIdentity, SessionIdentity, ThreadIdentity


class SidebarThreadIdentity(ThreadReferenceReader[SessionIdentity]):
    """A retired peer's old name must never address a replacement thread."""

    def __init__(self, root):
        self.root = root

    def current(self, reference):
        return ThreadIdentity(reference.incarnation, self.root)

    def retired(self, reference):
        return LocalThreadIdentity(f"{reference.name} (gone)")
