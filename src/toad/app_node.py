"""Native nodes bound to Toad's application contract."""

from __future__ import annotations

from toad.settings_scope import SettingsReader


class AppScoped:
    """Carries a `ToadApp` reference as ``self.app``: a plain mixin with no toolkit base, so
    Qt widgets can declare the same application-refinement type ``ToadNode`` gives Textual
    widgets, without dragging DOMNode into the Qt metaclass's MRO.
    """

    app: object


class ToadNode(AppScoped, SettingsReader):
    """Keep the application refinement on one shared native Textual parent."""
