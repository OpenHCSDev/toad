"""Native nodes bound to Toad's application contract."""

from __future__ import annotations

from toad.settings_scope import SettingsReader


class ToadNode(SettingsReader):
    """Read settings through the native Textual node and its scope."""
