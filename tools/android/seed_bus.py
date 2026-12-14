"""Give the private Android check the same human sender a local UI creates."""

import sys
from pathlib import Path

from agent_comms.comms import wire
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.registry_store import RegistryStore


def seed(root: Path, project: Path) -> None:
    RegistryStore.at(root).prepare_native_root()
    wire(root).messaging.user_identity(Checkout(project))


if __name__ == "__main__":
    seed(Path(sys.argv[1]), Path(sys.argv[2]))
