"""The prompt's decisions without a toolkit: Textual's `Prompt` and Qt's `Composer` inherit them.

What a composer submits to, whether its queue holds Enter, what its queue summary says,
which glyph leads the input, how a returned draft joins what was typed since, and the
status the info bar shows all live here. The frontends keep their own editor, focus and
paint calls.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import ClassVar

from agent_comms.messaging.message_files import FileUpload
from agent_comms.nominal.declared_family import DeclaredFamily
from metaclass_registry import AbstractHooksMeta
from ui_theme.scheme import (
    ForegroundColour,
    InputToneColour,
    PromptToneColour,
    ThemeColour,
    TurnBandColour,
)

from toad.client.composer_pool import RebindableComposer
from toad.client.input_decision import InputDecision
from toad.client.mention_completion import MentionCompletion
from toad.client.theme_tones import InputPlaceholderToneColour
from toad.setting_declarations import EachOpenWidget


class ComposerPrimaryView(metaclass=AbstractHooksMeta):
    """Native presentation of the shared primary action."""

    @abstractmethod
    def show_primary(self, glyph: str, title: str) -> None: ...

    def show_stop(self, glyph: str, title: str) -> None:
        self.show_primary(glyph, title)


class ComposerPrimaryAction(DeclaredFamily, affix="PrimaryAction"):
    """What the composer's primary frame button does: send typed/attached input, or stop
    the conversation's active turn when the input box has no unsent content."""

    glyph: ClassVar[str]
    title: ClassVar[str]

    def present(self, view: ComposerPrimaryView) -> None:
        view.show_primary(self.glyph, self.title)

    @abstractmethod
    def trigger(self, composer: PromptComposer) -> None: ...

class SendPrimaryAction(ComposerPrimaryAction):
    """Send typed text or attached files."""

    glyph = "➤"
    title = "Send"

    def trigger(self, composer: PromptComposer) -> None:
        composer.submit()


class StopPrimaryAction(ComposerPrimaryAction):
    """Stop the conversation's currently running turn."""

    glyph = "■"
    title = "Stop turn"

    def present(self, view: ComposerPrimaryView) -> None:
        view.show_stop(self.glyph, self.title)

    def trigger(self, composer: PromptComposer) -> None:
        composer.cancel_turn()

SEND_PRIMARY_ACTION = SendPrimaryAction()
STOP_PRIMARY_ACTION = StopPrimaryAction()


class PromptSettingEffects:
    """A prompt follows the input box settings: these are their effects on every open
    prompt, Textual's `Prompt` and Qt's `Composer` alike. Each reads through the prompt's
    own settings scope, so a view's override reaches only that view's prompt."""

    @EachOpenWidget
    def apply_input_layout(self) -> None:
        """The input box setting changed: the prompt takes the room it now names."""
        self.place_input_box()

    @EachOpenWidget
    def apply_input_text(self) -> None:
        """The placeholder or a leading symbol changed: the prompt shows the new text."""
        self.update_prompt()

    @EachOpenWidget
    def apply_delivery_preview(self) -> None:
        """The delivery preview was turned on or off: the prompt reads it again and shows its
        queue rows, or drops them for the held count, at once."""
        self.kept_delivery_preview = None
        self.sync_queue()


@dataclass(frozen=True)
class ComposerTail:
    """The trailing control group's left edge and visual text row, in native units."""

    left: int
    row: int


class InputBox(metaclass=AbstractHooksMeta):
    """The box a prompt is typed into, whether or not it delivers what is typed: the settings
    it reads, its tones, how many lines it shows before it scrolls, and the glyph that leads
    it. Every composer has one, and so does a draft (Textual's `DraftPrompt`, Qt's
    `DraftComposer`), which hands its text to its owner instead of a conversation."""

    maximum_editor_viewport_percent: ClassVar[int] = 50
    """The visible viewport the editor may occupy before its own scrolling takes over.

    Textual expresses this as ``vh`` and Qt resolves it to native pixels after Android's
    keyboard resizes the window.  It is one layout fact, not a terminal percentage beside
    a phone-only line count.
    """
    # The surface the composer's area is painted on, a tier off the transcript above it.
    area_tone: ClassVar[type[ThemeColour]] = PromptToneColour
    # The field typed into, a tier off that area: each interactive part of the composer is its
    # own surface, in both frontends.
    input_tone: ClassVar[type[ThemeColour]] = InputToneColour
    text_colour: ClassVar[type[ThemeColour]] = ForegroundColour
    placeholder_colour: ClassVar[type[ThemeColour]] = InputPlaceholderToneColour

    @abstractmethod
    def submit(self) -> None:
        """The native input trigger hands the current edit to its existing submission path."""

    @staticmethod
    def trailing_controls(
        available_width: int,
        controls_width: int,
        last_line_width: Callable[[], int],
        text_lines: int,
        visible_lines: int,
        gap: int = 0,
    ) -> ComposerTail:
        """Right-anchor one group after the text; completed rows keep their full width.

        Native editors measure their actual wrapped text, not character-count estimates.
        When the editor scrolls, its controls get their own row below the viewport.
        """
        left = max(0, available_width - controls_width)
        if text_lines > visible_lines:
            return ComposerTail(left, visible_lines)
        row = max(0, visible_lines - 1)
        if last_line_width() + gap > left:
            row += 1
        return ComposerTail(left, row)

    @property
    @abstractmethod
    def settings(self):
        """The settings whose `ui.input` symbols lead the input."""

    @classmethod
    def visible_editor_lines(
        cls, typed_lines: int, viewport_height: int, line_height: int, vertical_room: int = 0
    ) -> int:
        """Lines shown before the editor scrolls, under the shared viewport limit.

        ``vertical_room`` is native room inside the editor that is not a text line (Qt's
        document margins).  Borders and the rest of the composer remain outside this editor
        limit in both frontends.
        """
        available = viewport_height * cls.maximum_editor_viewport_percent // 100 - vertical_room
        limit = max(1, available // max(1, line_height))
        return min(max(1, typed_lines), limit)

    def prompt_symbol(self, text: str, shell_mode: bool) -> str:
        """The glyph that leads the input: shell, multiline or the agent prompt (``❯``)."""
        symbols = self.settings.ui.input
        if shell_mode:
            return symbols.shell_symbol
        return symbols.multiline_symbol if "\n" in text or "```" in text else symbols.agent_symbol

    @property
    @abstractmethod
    def text(self) -> str:
        """The plain text currently in the editor."""

    @abstractmethod
    def show_failure(self, text: str) -> None:
        """Say, under the input, why something typed or attached did not go."""


class PromptComposer(InputBox, RebindableComposer):
    """A conversation's composer: its submission owner, queue and leading glyph."""

    submissions: object | None
    kept_delivery_preview: bool | None = None
    """The delivery-preview setting as this prompt last read it, until it changes
    (`PromptSettingEffects.apply_delivery_preview`): a queue sync reads it several times, and
    each read resolved it through the settings scope again (~8% of the phone's main thread
    during a burst of arrivals, 2026-11-18)."""
    queue_summary_lines: ClassVar[int] = 3
    """The queue summary's most lines; a longer one is cut there, so its wrapping never
    pushes the history further."""
    # The delivery and queue lines' band over the composer's area.
    queue_tone: ClassVar[type[ThemeColour]] = TurnBandColour

    @property
    def operational_submissions(self):
        if self.submissions is None:
            raise RuntimeError("Operational prompt requires its submission owner")
        return self.submissions

    @property
    def conversation(self):
        """The view this composer submits to; its submission owner holds it, so the
        composer answers the same whether it is mounted inside that view or beside it."""
        return self.operational_submissions.view

    @property
    def input_decision(self) -> InputDecision:
        return self.operational_submissions.input_decision

    @property
    def agent_ready(self) -> bool:
        return self.input_decision.allows

    @property
    def holds_input(self) -> bool:
        """Whether this composer's queue takes Enter or waits to be sent; its source answers."""
        return self.operational_submissions.holds_input

    @property
    def offers_send_now(self) -> bool:
        """Send now (Ctrl+Enter) sends ahead while input is held for a ready agent."""
        return self.agent_ready and self.holds_input

    @property
    def shows_delivery_preview(self) -> bool:
        """The `ui.input.delivery_preview` setting: the queue rows above the prompt, or only
        the held count in the info bar."""
        if self.kept_delivery_preview is None:
            self.kept_delivery_preview = bool(self.settings.ui.input.delivery_preview)
        return self.kept_delivery_preview

    @property
    def shows_delivery_controls(self) -> bool:
        """The delivery controls row ("Enter queues · Send now") shows while Send now is
        offered and the preview is on; with it off, Ctrl+Enter still sends ahead."""
        return self.shows_delivery_preview and self.offers_send_now

    @property
    def queue_summary(self) -> str:
        """The queue rows' text; while the preview is off nothing is read for them."""
        return self.operational_submissions.queue_summary if self.shows_delivery_preview else ""

    @property
    def queue_hint(self) -> str:
        """The info bar's held count: shown whenever the summary band above the prompt is empty
        (either because `ui.input.delivery_preview` is off, or because the source folds held
        delivery status out of the multi-line summary band into the info bar)."""
        return "" if self.queue_summary else self.operational_submissions.queue_hint

    @abstractmethod
    def sync_queue(self) -> None:
        """Show the queue rows, the delivery controls and the held count as the shared answers say."""

    def offer_files(self, takes_files: bool) -> None:
        """Whether this composer's bus takes files. A prompt to an agent attaches none, so it
        offers none either way; a message composer offers Attach while its bus takes them."""

    def restore_draft(self, text: str) -> None:
        """Join returned text to what is typed (`restored_suffix`)."""
        if suffix := self.restored_suffix(self.text, text):
            self.append_to_draft(suffix)

    @abstractmethod
    def append_to_draft(self, suffix: str) -> None:
        """Put `suffix` at the end of what is typed, as an edit the reader can undo."""

    def restore(self, draft) -> None:
        """A send that did not land comes back as the draft."""
        self.restore_draft(draft.source_text)

    def take_files(self) -> tuple[FileUpload, ...]:
        """The files the input being sent carries: an agent prompt attaches none."""
        return ()

    @property
    def has_unsent_content(self) -> bool:
        """Whether the input box currently holds unsent text (message composers add files)."""
        return bool(self.text.strip())

    @property
    def primary_action(self) -> ComposerPrimaryAction:
        """Switch the primary button to Stop while a turn is active and the box is empty."""
        if not self.has_unsent_content and self.conversation.can_cancel_turn:
            return STOP_PRIMARY_ACTION
        return SEND_PRIMARY_ACTION

    def cancel_turn(self) -> None:
        """Stop the active turn on the conversation this composer targets."""
        self.conversation.cancel_active_turn()

    @staticmethod
    def restored_suffix(current: str, text: str) -> str:
        """What a send that did not land appends to the draft: nothing when the draft
        already holds it, else the text after a blank line."""
        if not text or current == text or current.endswith("\n\n" + text):
            return ""
        return ("\n\n" if current else "") + text


class ComposerStatus:
    """The status the info bar shows: why compose is held, else the thread's own status
    from its owner (Core's configuration answer for a CLI thread, the context measurement
    for a native agent)."""

    thread_status: object = ""
    composer_block: str = ""

    def composed_status(self):
        return self.composer_block or self.thread_status


class ComposerOffer(ABC):
    """One completion row offered above a composer: its display label and optional detail."""

    @property
    @abstractmethod
    def offer_label(self) -> str: ...

    @property
    def offer_detail(self) -> str:
        return ""


class SlashCommandOffer(ComposerOffer):
    """A slash-command completion offer: command spelling + help detail."""

    match: object

    @property
    def offer_label(self) -> str:
        return self.match.command.command

    @property
    def offer_detail(self) -> str:
        return self.match.command.help


class MentionCandidateOffer(ComposerOffer):
    """A thread/peer mention completion offer."""

    candidate: object

    @property
    def offer_label(self) -> str:
        return MentionCompletion.label(self.candidate)
