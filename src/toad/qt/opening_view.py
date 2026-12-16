"""Qt's thread-navigation opening placeholder.

Mounted immediately on row-tap so the user sees a loading state while the thread's
metadata resolves off the loop; `prepared.bind(view)` swaps the real content in once
the navigation read completes. Minimal by design — it only has to satisfy
`SessionScope` + `.id` + `.opening_failed` for `session_navigation.new` to mount it
and for `ThreadOpening.run` to drive it.

Decoupling point: Qt's `ThreadOpening.__init__` no longer imports Textual's
`MainScreen`, which cuts the entire Textual-widget pyramid out of the Qt
reachable graph (textual_colours, watchdog, pathspec, ncurses, …).
"""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QLabel, QVBoxLayout
from ui_theme.clock import AnimationClock
from ui_theme.scheme import BackgroundColour

from toad.client.line_blocks import FailureRole
from toad.client.pending import ThreadOpening
from toad.client.session_scope import SessionScope
from toad.qt.float_layer import QtPendingIndicator
from toad.qt.lines import QtLineRenderer
from toad.qt.metrics import UiGap
from toad.qt.page import QtNonTranscriptWidget


class QtOpeningSessionView(SessionScope, QtNonTranscriptWidget):
    """The Qt placeholder a `ThreadOpening` mounts while async navigation runs.

    `session_navigation.new(identity, lambda: view, ...)` accepts any `SessionScope`
    factory; this view carries just enough state (`.id`, `.opening_failed`) for the
    `ThreadOpening` flow to drive it before `prepared.bind(view)` replaces the content.
    """

    def __init__(self, title: str, renderer: QtLineRenderer, clock: AnimationClock) -> None:
        super().__init__()
        self._renderer = renderer
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setObjectName("opening-session")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.id = ""  # workspace_sessions.prepare assigns the real mode name on mount
        self._title = title
        self._error: Exception | None = None
        layout = QVBoxLayout(self)
        layout.setContentsMargins(UiGap.page, UiGap.page, UiGap.page, UiGap.page)
        # Textual's opening screen shows `ThreadLoading` swept in the theme's colours; Qt
        # shows the same words with Toad's activity sweep, once the shared delay passes so
        # a fast open never flashes it.
        self.pending = QtPendingIndicator(renderer, clock, self)
        self._label = QLabel(self)
        self._label.setObjectName("opening-error")
        self._label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._label.setWordWrap(True)
        self._label.hide()
        layout.addStretch(1)
        layout.addWidget(self.pending)
        layout.addWidget(self._label)
        layout.addStretch(1)
        renderer.themed(self, self._paint_theme)
        QTimer.singleShot(int(self.pending.pending_delay * 1000), self, self.show_waiting)

    def _paint_theme(self) -> None:
        bg = self._renderer.theme(BackgroundColour)
        err = self._renderer.colour(FailureRole)
        self._renderer.apply_sheet(
            self,
            f"#opening-session {{ background: {bg}; }}"
            f"#opening-error {{ color: {err}; background: transparent; }}",
        )

    def show_waiting(self) -> None:
        if self._error is None:
            self.pending.show_pending(ThreadOpening)

    def opening_failed(self, error: Exception) -> None:
        """Called by `ThreadOpening.run` on a failed navigation; repaint the label
        so the user sees the reason without the row silently doing nothing."""
        self._error = error
        self.pending.clear_pending(ThreadOpening)
        self._label.setText(f"Opening {self._title} failed:\n{error}")
        self._label.show()

    # SessionScope lifecycle methods raise NotImplementedError by default. The opening
    # view holds no Core subscriptions, no presentation and no wire binding — it's a
    # pure placeholder until `prepared.bind(view)` swaps the real view in. Overriding
    # these as no-ops lets `session_navigation.close_views` / `.detach_all` tear the
    # opening view down cleanly without having to guard every call site.

    def belongs_to_wire(self, root) -> bool:
        """Opening view is wire-agnostic until it's replaced by the bound view."""
        return False
