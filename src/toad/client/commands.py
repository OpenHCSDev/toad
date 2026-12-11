"""Shared command context, target actions and command discovery.

Native menu/dialog/clipboard operations stay on native members.
The shared contract owns target selection, command availability,
action state and the absent/held execution family.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from asyncio import CancelledError
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from agent_comms.messaging.channel_targets import (
    ChannelSelection,
    CommandTarget,
    NoChannel,
)
from agent_comms.planning.goal_actions import GoalAction
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.agent_settings_wire import SettingsScopeContext
from metaclass_registry import AbstractHooksMeta

from toad.client.connection import Observing
from toad.client.host import CommsHost
from toad.flash_host import FlashHost


class CommandContextChanged(CancelledError):
    """A command's captured target context is no longer current."""


class CommandContext(ABC):
    """What a conversation's contextual commands address: a target, or none."""

    @abstractmethod
    def available_actions(self) -> tuple:
        """The backend thread actions offered here; read off the event loop."""

    @abstractmethod
    def choices_of(self, command: SharedContextualCommand) -> tuple[SharedContextualCommand, ...]:
        """`command` as a choice here, when it applies."""

    @abstractmethod
    def suggestions_of(self, command: SharedContextualCommand) -> tuple:
        """The completions `command` offers here."""


class NoTargetContext(CommandContext):
    """A page with no command target (a retired or closed history): its conversation keeps
    only its local commands."""

    def available_actions(self) -> tuple:
        return ()

    def choices_of(self, command: SharedContextualCommand) -> tuple[SharedContextualCommand, ...]:
        return ()

    def suggestions_of(self, command: SharedContextualCommand) -> tuple:
        return ()


@dataclass(frozen=True)
class SharedTargetContext(CommandContext):
    """The target a command operates on, typed against the shared host contract.

    Native TargetContext inherits this and adds menu/widget methods.
    """

    app: CommsHost
    observed: Observing
    subject: CommandTarget
    actor: str
    project: Checkout
    mode: str | None = None
    channel: ChannelSelection = field(default_factory=NoChannel)
    targets: tuple[CommandTarget, ...] = ()
    settings_context: SettingsScopeContext = field(kw_only=True)

    @property
    def selection(self) -> tuple[CommandTarget, ...]:
        return self.targets or (self.subject,)

    @property
    def selected_targets(self) -> tuple[str, ...]:
        return tuple(name for target in self.selection for name in target.destination_names)

    @property
    def title(self) -> str:
        names = self.selected_targets
        return ", ".join(names) if names else str(self.project)

    def choices_of(self, command: SharedContextualCommand) -> tuple[SharedContextualCommand, ...]:
        return (command,) if command.available(self) else ()


class SortCapable(ABC):
    """Capability mixin for commands that can sort channel members.
    The shared command checks availability; the native member implements
    the sort dialog through its framework's widgets."""

    @abstractmethod
    def available_for_channel(self, channel: str, ctx: SharedTargetContext) -> bool: ...

    @abstractmethod
    def execute_sort(self, channel: str, ctx: SharedTargetContext) -> None: ...


class LocalCommand:
    """A command the interface interprets before anything is submitted.

    A command declared on this class itself acts on the agent session behind its
    conversation, so only an agent conversation runs it. The members below need less,
    so more conversations run them: each capability is the family of commands one
    conversation contract runs.
    """


class TranscriptLocalCommand(LocalCommand):
    """Needs only a conversation that draws its own transcript and team view."""


class ThreadLocalCommand(TranscriptLocalCommand):
    """Needs only a conversation bound to one thread (`AddressesItsThread`): it acts on that
    thread through Core, whether an agent session runs behind the view or a CLI reads its
    inbox."""


class ViewLocalCommand(ThreadLocalCommand):
    """Needs only a conversation view: it acts on the view's targets or the host."""


class CommandRefused(ValueError):
    """A command, as typed, cannot run here; its text tells the user why.

    The catalog shows it under the prompt and keeps the text from being sent."""


class ConversationCommands(FlashHost, metaclass=AbstractHooksMeta):
    """What a command does to the conversation it runs in, a `FlashHost`: a command's short
    notice under the prompt is the conversation's flash (this declared the three flash
    hooks again, abstract, beside `FlashHost`'s).

    Commands call only these and the conversation's host; each frontend's conversation
    inherits the contract it implements and owns how each hook happens on screen. A
    conversation view runs the view commands; a transcript conversation and an agent
    conversation each run more.
    """

    app: CommsHost
    local_commands: ClassVar[type[LocalCommand]] = ViewLocalCommand

    def open_status(self) -> None:
        """A click on the status line; a view with no thread of its own does nothing."""

    @abstractmethod
    async def command_target_context(self) -> CommandContext: ...

    @abstractmethod
    async def read_command_catalog(self):
        """The commands this conversation offers, read once for one completion or run."""

    @abstractmethod
    def update_slash_commands(self) -> None: ...


class OpensStatus:
    """Activate the status row's conversation, independently of its settings scope."""

    @property
    @abstractmethod
    def status_owner(self) -> ConversationCommands: ...

    def activate(self) -> None:
        self.status_owner.open_status()


class ThreadConversationCommands(ConversationCommands):
    """A conversation bound to one thread runs the commands that act on that thread."""

    local_commands = ThreadLocalCommand

    def open_status(self) -> None:
        """The status line names the thread's model: a click on it opens the model picker."""
        self.focus_model_choice()

    @abstractmethod
    def focus_model_choice(self) -> None:
        """Open this thread's model picker."""


class TranscriptConversationCommands(ThreadConversationCommands):
    """A conversation that draws its own transcript, so it can add notes to it and clear
    it, and that can open the team view."""

    local_commands = TranscriptLocalCommand

    @abstractmethod
    def open_team(self, teammate: str) -> None:
        """Open the live team view, on one teammate when named."""

    @abstractmethod
    def about_markdown(self) -> str:
        """The /toad:about report for this installation and its Core."""

    @abstractmethod
    async def post_markdown(self, markdown: str) -> None:
        """Add a Markdown note to the conversation."""

    @abstractmethod
    async def prune_window(self, low_mark: int, high_mark: int) -> None: ...


class AgentConversationCommands(TranscriptConversationCommands):
    """A conversation with an agent session behind it, which also runs the commands
    that act on that agent and its session."""

    project_path: Checkout
    local_commands = LocalCommand

    @property
    @abstractmethod
    def agent_title(self) -> str | None:
        """The connected agent's name, if one is connected."""

    @property
    @abstractmethod
    def can_compact(self) -> bool:
        """Whether the current turn allows compacting the model context now."""

    @property
    @abstractmethod
    def turn_busy(self) -> bool:
        """Whether an agent turn is running."""

    @abstractmethod
    def provider_login(self) -> object:
        """Start the agent's own provider login."""

    @abstractmethod
    async def change_project(self, path: Path) -> None: ...

    @abstractmethod
    async def change_goal(self, action: type[GoalAction], text: str = "") -> None: ...

    @abstractmethod
    async def refresh_goal(self) -> None: ...

    @abstractmethod
    def request_compaction(self, instructions: str | None) -> None: ...

    @abstractmethod
    async def rename_session(self, name: str) -> None: ...

    @abstractmethod
    async def cancel_agent(self) -> None:
        """Ask the agent to stop its running turn."""

    @abstractmethod
    def close_session(self) -> None:
        """Close the session this conversation shows."""

    @abstractmethod
    def request_new_session(self, prompt: str) -> None:
        """Open a new session in this conversation's working directory."""

    def default_testimonial_text(self):
        """Build the default testimonial message using the active agent title when present."""
        return f"I'm running {self.agent_title} in the terminal with Toad." if self.agent_title is not None else 'Try Toad, the universal interface for AI in your terminal'


class SharedContextualCommand(ABC):
    """A command available for a target context. Native commands inherit this
    alongside their framework's command registration (SlashCommand, etc.)."""

    command: str
    requires_confirmation: bool = False

    @abstractmethod
    def available(self, ctx: SharedTargetContext) -> bool: ...

    @abstractmethod
    def label(self, ctx: SharedTargetContext) -> str: ...

    @abstractmethod
    def execute(self, ctx: SharedTargetContext) -> None: ...

    async def apply(self, conversation: ConversationCommands, ctx: SharedTargetContext) -> bool:
        if await conversation.command_target_context() != ctx:
            raise CommandContextChanged("Command target changed; refresh this view")
        if not self.available(ctx):
            raise CommandRefused("Action is no longer available for this target")
        self.execute(ctx)
        conversation.update_slash_commands()
        return True
