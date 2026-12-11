"""The rows under a conversation's transcript, without a toolkit.

Textual's `Conversation.compose` draws, under the transcript: the flash notice, the
`PromptStack` (activity sweep, the session-status disclosure, the goal bar, the prompt)
and, inside the prompt, its info bar (editing mode, status line). Each row's decision
lives here; Textual's widgets and the Qt widgets inherit the same parent and only paint.

- `FlashNotice` — the transient centred notice ("Agent Comms connected"), its tone and
  how long it stays.
- `ObservedSweep` — the activity sweep, painted from its owner's `working()` answer.
- `SessionStatusTitle` — the collapsed session-status line: its role by status type and
  its text from the status row, saved history and delivery.
- `SettingVisible` — a row a UI setting shows or hides (`ui.info_bar`, `ui.status_line`).
- `EditingModeBadge` — the info bar's editing-mode badge (``STANDARD`` while unfocused).
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Iterable
from typing import ClassVar

from agent_comms.registry.thread_presentation import (
    SessionDisconnected,
    ThreadPresentationStatus,
    ThreadRetired,
    WorkingThreadPresentationStatus,
)
from agent_comms.ui_model.delivery import DeliveryView
from agent_comms.ui_model.status import ThreadStatusModel
from metaclass_registry import AbstractHooksMeta
from metaclass_registry.mro_dispatch import handles
from ui_theme.effects import ACTIVITY_SWEEP, Ribbon
from ui_theme.scheme import (
    BackgroundColour,
    ForegroundColour,
    MutedColour,
    PromptToneColour,
    SidebarToneColour,
    ThemeColour,
)

from toad.client.line_blocks import LineRole, MutedRole, NoticeRole, WorkingRole
from toad.core.projection import MroProjection
from toad.key_modes import Standard


class SweepEffect:
    """Shared activity ribbon declaration for Textual's `Throbber` and Qt's `ActivitySweep`."""

    effect: ClassVar[Ribbon] = ACTIVITY_SWEEP
    tone = BackgroundColour


class ReadsBusy:
    """What shows that a conversation works, read from its existing activity owner and never
    kept as a busy mirror. The owner's answer is `WorkingStatusOwner.working()`: the turn is
    busy, the observed thread is working, or saved history is loading. Textual's sweep and
    Qt's thread bar."""

    def __init__(self, read_busy: Callable[[], bool], **kwargs) -> None:
        self._read_busy = read_busy
        super().__init__(**kwargs)

    def read_busy(self) -> bool:
        return self._read_busy()


class ObservedSweep(ReadsBusy, SweepEffect):
    """The activity sweep drawn from an existing activity owner. The ribbon and its cadence are
    the shared `ACTIVITY_SWEEP`."""


class SessionStatusTitle(MroProjection[type[LineRole]]):
    """The collapsed session-status line: what the observed thread is doing, with saved
    history and delivery joined after it, inked by the status's type; disclosed, it offers
    "Inspect session", which opens the session details of the view the row belongs to."""

    inspect_label: ClassVar[str] = "Inspect session"

    async def inspect(self) -> None:
        """Open the session details of the view this row belongs to; a view without any has none
        to open."""

    @handles(ThreadPresentationStatus)
    def idle_role(self, status) -> type[LineRole]:
        return NoticeRole if status.details else MutedRole

    @handles(WorkingThreadPresentationStatus)
    def working_role(self, status) -> type[LineRole]:
        return WorkingRole

    @handles(ThreadRetired)
    def retired_role(self, status) -> type[LineRole]:
        return NoticeRole

    @handles(SessionDisconnected)
    def disconnected_role(self, status) -> type[LineRole]:
        return NoticeRole

    def title_role_for(self, row: ThreadStatusModel, cursor) -> type[LineRole]:
        """The title's ink: the row's status as the saved-history cursor presents it."""
        return self.project_value(cursor.present_status(row.status))

    def summary_title(self, row: ThreadStatusModel, history: Iterable[str], delivery: DeliveryView) -> str:
        """The collapsed row: its status, saved history and what delivery has to say.

        Delivery's parts come from delivery, which is the point: this line used to spell
        the notice count itself while the bar inside the expanded contents spelled the same
        count its own way. One owner now, joined by whoever is joining."""
        return " · ".join((
            *row.summary, *history,
            *delivery.parts(),
            *(("Delivery unavailable",) if delivery.error else ()),
        ))

    @staticmethod
    def detail_text(row: ThreadStatusModel) -> str:
        """The status is already the disclosure's title, not a second row inside."""
        return "\n".join(row.lines[1:])

    @staticmethod
    def shown(row: ThreadStatusModel) -> bool:
        return bool(row.summary and row.summary[0])


class DeliveryDetailsPage:
    """The session-details page "Inspect session" opens: its title, the overview, the
    inputs with no confirmed start and what the earlier notices mean."""

    details_title: ClassVar[str] = "Session details"
    pending_explanation: ClassVar[str] = (
        "These inputs have no confirmed start. They may still be queued. "
        "They are not automatically retried.")
    history_explanation: ClassVar[str] = (
        "Earlier notices are not awaiting a start in the owner's current turn or queue, "
        "or predate delivery tracking. A notice is not proof that an input is unread. "
        "Clearing hides the notice only: it does not confirm delivery, mark messages "
        "read, or retry inputs. Cleared notices remain available here.")

    @staticmethod
    def error_text(delivery: DeliveryView, error: str) -> str:
        return delivery.error or error


class SettingVisible:
    """A row one boolean UI setting shows or hides."""

    visibility_setting: ClassVar[str]

    @property
    def has_setting_content(self) -> bool:
        """Ordinary rows have content; native optional rows derive it from what they draw."""
        return True

    def __init_subclass__(cls, *, setting: str | None = None, **kwargs):
        super().__init_subclass__(**kwargs)
        if setting is not None:
            cls.visibility_setting = setting

    configuration_state: object
    """The settings this row reads: its nearest settings scope's (the view's own, else the
    app's)."""

    def setting_visible(self, configuration_state) -> bool:
        return self.has_setting_content and bool(configuration_state.get_resolved_value(self.visibility_setting))

    def apply_setting_visibility(self) -> None:
        """Show or hide the row as its setting now resolves (the visibility effect)."""
        self.show_setting(self.setting_visible(self.configuration_state))

    @abstractmethod
    def show_setting(self, visible: bool) -> None:
        """Show or hide the native row."""


class EditingModeBadge(metaclass=AbstractHooksMeta):
    """The info bar's editing-mode badge: the editor's mode while it has focus, else the
    standard mode, as the TUI shows ``STANDARD`` under an unfocused prompt.

    Subtle muted status pill over the sidebar/surface tone so it reads as mode chrome
    rather than a bright clickable action button."""

    badge_foreground: ClassVar[type[ThemeColour]] = MutedColour
    badge_background: ClassVar[type[ThemeColour]] = SidebarToneColour

    def present_editing_mode(self, mode, focused: bool) -> None:
        self.show_mode_label((mode if focused else Standard()).label)

    @abstractmethod
    def show_mode_label(self, label: str) -> None:
        """Paint the badge text."""
