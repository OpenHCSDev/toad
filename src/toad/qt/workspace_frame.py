"""Qt's `WorkspaceHosted` adapter: Qt widgets reach their top-level `QtToadApp`
workspace frame through `QWidget.window(self)` instead of Textual's `Widget.screen`."""

from __future__ import annotations

from PySide6.QtWidgets import QWidget

from toad.workspace_frame import WorkspaceFrame as WorkspaceFrameProto
from toad.workspace_frame import WorkspaceHosted


class QtWorkspaceHosted(WorkspaceHosted):
    """A Qt widget hosted inside the top-level `QtToadApp`: Qt reaches its
    workspace frame through `QWidget.window(self)` instead of Textual's `Widget.screen`
    (using `QWidget.window(self)` works even when a subclass like `QtConversation` shadows
    `.window` for its scroll surface)."""

    @property
    def screen(self) -> WorkspaceFrameProto:
        return QWidget.window(self)
