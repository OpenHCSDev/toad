"""The Textual app's session entries: each builds the screen for the tab identities it shows.

The shared entries in `toad.client` own identity, projection and lifetime; a member here
adds only its Textual view, and the app selects it through `TextualSessionEntry`.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from agent_comms.projects.checkouts import Checkout

from textual.app import ComposeResult
from textual.widget import Widget
from toad.acp.agent_log import AgentLog
from toad.client.history_entry import HistorySessionEntry
from toad.client.session_entry import (
    NativeSessionEntry,
    PreviewSessionEntry,
)
from toad.client.tab_identity import SessionTabIdentity
from toad.client.tab_identity.kinds import CommsTab
from toad.column_layout import ColumnLayout
from toad.configured_view import ConfiguredView
from toad.launch_binding import AgentBinding
from toad.screens.comms import CommsScreen
from toad.screens.main import MainScreen
from toad.screens.session_view import SessionBody, SessionContents, SessionView
from toad.session_actions import ReturnToViewAction
from toad.session_host import SessionEntries, SessionNavigator
from toad.widgets.acp_log import AcpLogPreview


class FileContents(ColumnLayout, SessionContents):
    def apply_layout_preferences(self):
        super().apply_layout_preferences()
        self.apply_column_layout()


class FilePreviewScreen(ConfiguredView, SessionView, can_focus=False, actions=(ReturnToViewAction,)):
    # FilePreview scrolls in its body (1325acc3), so the body takes focus and the close key.
    AUTO_FOCUS = "TextArea, FilePreview > VerticalScroll"
    def __init__(self, path: Path, content: Callable[[], Widget]) -> None:
        super().__init__(name=path.name)
        self.project_path = path.parent
        self.preview = content()

    @property
    def project_root(self) -> Path:
        return self.project_path

    def compose(self) -> ComposeResult:
        with SessionBody():
            yield self.thread_sidebar
            with FileContents():
                yield self.preview


class TextualSessionEntry(SessionEntries):
    """The Textual app's entry family."""


class TextualNativeSessionEntry(TextualSessionEntry, NativeSessionEntry, shows=(SessionTabIdentity,)):
    """An agent or mailbox session, viewed in a Textual MainScreen."""

    @staticmethod
    def session_view(
        app,
        project: Checkout,
        binding: AgentBinding,
        *,
        session_pk: int,
        initial_prompt: str | None = None,
    ) -> MainScreen:
        return MainScreen(project, binding, session_pk=session_pk, initial_prompt=initial_prompt)


class TextualHistorySessionEntry(TextualSessionEntry, HistorySessionEntry, shows=(CommsTab,)):
    """The shared conversation entry, viewed in a Textual CommsScreen."""

    def __call__(self, sessions: SessionNavigator):

        key = self.key
        return CommsScreen(
            project_path=self.project,
            identity=self.viewer_identity,
            conversation=key.conversation,
            wire_root=key.root,
            settings_context=self.initial_settings_context,
        )




class TextualAcpLogSessionEntry(
    TextualSessionEntry,
    PreviewSessionEntry,
    shows=(AgentLog,),
):
    """An agent's ACP log, viewed in a Textual FilePreviewScreen."""

    def content(self):

        return AcpLogPreview(self.path)

    def __call__(self, sessions: SessionNavigator):

        return FilePreviewScreen(self.path, self.content)

    @property
    def title(self) -> str:
        return f"ACP log · {self.path.stem}"
