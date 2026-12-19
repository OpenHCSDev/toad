"""Report import origins in one fresh interpreter without rescanning the module table."""

from importlib.abc import MetaPathFinder
import importlib
from importlib.machinery import ModuleSpec
import json
from collections.abc import Sequence
import sys
from types import FrameType, ModuleType


class ImportOrigins(MetaPathFinder):
    """Observe each module's first lookup while leaving its loader untouched."""

    def __init__(self) -> None:
        self.loaded_by: dict[str, str] = {}

    def find_spec(
        self, fullname: str, path: Sequence[str] | None = None,
        target: ModuleType | None = None,
    ) -> ModuleSpec | None:
        frame: FrameType | None = sys._getframe(1)
        while frame is not None:
            importer = frame.f_globals.get("__name__")
            if importer is not None and not (
                importer == "importlib"
                or importer.startswith(("_frozen_importlib", "importlib."))
            ):
                self.loaded_by.setdefault(fullname, importer)
                break
            frame = frame.f_back
        return None


def main() -> None:
    before = frozenset(sys.modules)
    origins = ImportOrigins()
    sys.meta_path.insert(0, origins)
    try:
        importlib.import_module(sys.argv[1])
    finally:
        sys.meta_path.remove(origins)
    print(json.dumps({name: origins.loaded_by.get(name) for name in sys.modules.keys() - before}))


if __name__ == "__main__":
    main()
