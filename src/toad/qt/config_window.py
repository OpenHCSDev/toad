"""OpenHCS-blueprint ``pyqt_reactive.ConfigWindow`` host for Toad's settings.

Mirrors OpenHCS's ``OpenHCSConfigWindow``: one thin ``ConfigDocumentFormat`` backed by
``FieldCodec`` JSON and one ``ToadConfigWindow(ConfigWindow)`` subclass that renders
``ToadSettings`` with provenance, reset and View Code.
"""

from __future__ import annotations

import json
from typing import ClassVar

from agent_comms.nominal.field_codec import FieldCodec
from pyqt_reactive.windows.config_window import (
    ConfigDocumentFormat,
    ConfigSaveParticipant,
    ConfigWindow,
    ConfigWindowTabSpec,
)

from toad.qt.presented_window import PresentedWindow


class ToadConfigDocument(ConfigDocumentFormat):
    """JSON source document format for Toad and Core ``FieldCodec`` config records."""

    def render(self, config: object, *, expected_config_type: type, clean_mode: bool) -> str:
        del expected_config_type, clean_mode
        return json.dumps(FieldCodec.encode(config), indent=2, sort_keys=True)

    def from_source(self, source: str, *, expected_config_type: type) -> object:
        return FieldCodec.decode(expected_config_type, json.loads(source))


class ToadConfigWindow(PresentedWindow, ConfigWindow):
    """``pyqt_reactive.ConfigWindow`` specialized for Toad's settings."""

    document_format: ClassVar[ConfigDocumentFormat] = ToadConfigDocument()


__all__ = [
    "ConfigSaveParticipant",
    "ConfigWindowTabSpec",
    "ToadConfigDocument",
    "ToadConfigWindow",
]
