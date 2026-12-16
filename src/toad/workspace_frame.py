"""The toolkit-neutral workspace-frame contract.

`WorkspaceHosted` widgets need a few things from their screen that neither Textual's
`Screen` nor Qt's `QWidget.window()` provides on its own: the set of attached history
windows, a deferral mechanism bound to the frame cycle, sidebar navigation and focus
hooks, lifecycle flags and the coordination root. Each backend's concrete frame
(Textual: `toad.screens.workspace.WorkspaceFrame`; Qt: `toad.qt.workspace_frame.QtWorkspaceFrame`)
satisfies this protocol, so a widget declaring `WorkspaceHosted` reaches its frame
through one typed surface regardless of toolkit.
"""

from __future__ import annotations

from abc import abstractmethod
from pathlib import Path

from toad.client.bus_identity import WireScoped
from toad.history_jump import JumpsToLatest


class WorkspaceFrame(WireScoped):
    """What a `WorkspaceHosted` widget asks of its screen.

    Both backends' concrete frame classes (`toad.screens.workspace.WorkspaceFrame` and
    `QtToadApp`) inherit this after their toolkit/history bases so C3 MRO resolves
    concrete implementations first while keeping one nominal contract surface.
    """

    @property
    @abstractmethod
    def history_windows(self) -> set[JumpsToLatest]:
        """Mounted history windows registered with this frame; each adds and removes
        itself for its lifetime."""
        raise NotImplementedError

    @property
    @abstractmethod
    def frame_presentation(self):
        """The frame's own presentation cycle; `.defer(owner, callback)` schedules work
        onto the next published frame."""
        raise NotImplementedError

    @property
    @abstractmethod
    def is_current(self) -> bool:
        """Whether this frame is the active one the reader is looking at."""
        raise NotImplementedError

    @property
    @abstractmethod
    def is_active(self) -> bool:
        """Whether this frame is currently receiving input and events."""
        raise NotImplementedError

    @abstractmethod
    def start_sidebar_navigation(self, sidebar) -> None:
        """Deferred-start the sidebar's own navigation at the next published frame."""
        raise NotImplementedError

    @abstractmethod
    def focus_sidebar_return(self) -> None:
        """Return focus to the widget the user was on when the sidebar opened."""
        raise NotImplementedError

    @abstractmethod
    def belongs_to_wire(self, root: Path) -> bool:
        """Whether this frame follows the given project root."""
        raise NotImplementedError

    @abstractmethod
    def reader_kept(self, window: JumpsToLatest) -> None:
        """Signal that a history window's reader is kept at its current row."""
        raise NotImplementedError


class WorkspaceHosted:
    """A widget whose native screen satisfies the shared workspace-frame contract."""

    @property
    def screen(self) -> WorkspaceFrame:
        """The containing workspace frame as the toolkit-neutral contract. Textual
        widgets inherit this alongside `Widget`, so `super().screen` yields the Textual
        `Screen`; the concrete Textual `WorkspaceFrame` structurally satisfies the
        protocol. Qt widgets override this to return their own `QtWorkspaceFrame`."""
        got = super().screen
        if not isinstance(got, WorkspaceFrame):
            raise TypeError(f"{type(got).__name__} does not satisfy WorkspaceFrame")
        return got
