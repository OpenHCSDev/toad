"""One contextual command projection for pointer menus and slash discovery."""

from __future__ import annotations

from abc import ABC
from dataclasses import dataclass
from pathlib import Path
from typing import Self

from agent_comms.projects.checkouts import Checkout

from agent_comms.cli_verbs.cli_command import TargetAction
from agent_comms.team.board_actions import BoardActionApplied, BoardActionOffer
from agent_comms.team.team_hud import TeamHud
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.sidebar import CommsBoardActionTool
from agent_comms.transport.tools.sidebar import CommsTargetActionsTool

from toad.client.commands import (
    CommandContext,
    CommandRefused,
    ConversationCommands,
    SharedContextualCommand,
    SharedTargetContext,
    SortCapable,
    ViewLocalCommand,
)
from toad.client.conversation import ConversationKind
from toad.client.host import CommsHost
from toad.slash_command import CommandPresentation, SlashCommand
from toad.thread_actions import ThreadAction


class TargetContext(SharedTargetContext):
    @classmethod
    def in_conversation(cls, app: CommsHost, root: str | Path, conversation: ConversationKind,
                        me: str, project: Checkout, mode: str | None) -> TargetContext:
        """The context a conversation's composer commands run in: its destination as the
        sidebar currently names it, read by `me` on the root the conversation came from."""
        access = app.coordination_access
        references = access.observation.observed().sidebar.observation.thread_names()
        return cls(app, access.observing(root), conversation.destination(references), me, project, mode)

    def current(self):
        self.app.coordination_access.selected(self.observed.root)
        return self

    def available_actions(self):
        access = self.app.coordination_access
        selected = access.selected(self.observed.root)
        actions = self.observed.core.call(CommsTargetActionsTool(
            project=self.project, targets=self.selection, channel=self.channel)).actions
        access.confirm(selected)
        return actions

    async def acquired(self):
        """A captured context is already acquired when a catalog reads it."""
        return self

    def execute_command(self, command):
        self.current()
        command.execute(self)

    def has_closable_session(self):
        """Whether this context names a live session mode that can be closed."""
        return self.mode is not None and self.app.has_session(self.mode)

    def suggestions_of(self, command):
        return tuple(TargetSuggestion(choice, self) for choice in self.choices_of(command))


class ContextualCommand(SharedContextualCommand, CommandPresentation, ABC):

    def target_choices(self, context: CommandContext):
        return context.choices_of(self)

    def completion(self, context: CommandContext):
        return context.suggestions_of(self)

    def parse_arguments(self, arguments: str) -> ContextualCommand:
        if arguments.strip():
            raise CommandRefused(
                "Use the current target; parameters are collected in the operation form"
            )
        return self


class AlwaysAvailableContextualCommand(SharedContextualCommand):
    """Contextual commands that are always available on their target."""

    def available(self, ctx: TargetContext) -> bool:
        return True


@dataclass(frozen=True)
class ThreadCommand(AlwaysAvailableContextualCommand, ContextualCommand):
    definition: TargetAction

    @property
    def command(self):
        return '/' + self.definition.declaration.declared_name

    @property
    def requires_confirmation(self) -> bool:
        return bool(self.definition.confirmation)

    def label(self, ctx):
        return self.definition.label

    def execute(self, ctx):
        ThreadAction.collect(ctx, self.definition)


@dataclass(frozen=True)
class BoardCommand:
    """One Core-owned rule action projected identically by Textual and Qt."""

    offer: BoardActionOffer

    @classmethod
    def for_hud(cls, hud: TeamHud) -> tuple[BoardCommand, ...]:
        """Project each retained Core offer once; both frontends consume this answer."""
        offers = dict.fromkeys(
            offer
            for packet in hud.packets
            for ping in packet.handled
            for offer in ping.board_actions(hud.teammate)
        )
        return tuple(cls(offer) for offer in offers)

    @property
    def label(self) -> str:
        return self.offer.label

    def execute(self, core: CoreAccess) -> BoardActionApplied:
        return core.call(CommsBoardActionTool(offer=self.offer))


class ViewCommand(ContextualCommand, SlashCommand, ViewLocalCommand):
    @classmethod
    def parse(cls, arguments: str) -> Self:
        if arguments.strip():
            raise CommandRefused("This action takes its target from the current view")
        return cls()

    def label(self, ctx: TargetContext) -> str:
        return self.help


class DirectMessagesCommand(ViewCommand, declared_name="dm"):
    help = "Direct messages"

    def available(self, ctx: TargetContext) -> bool:
        names = ctx.selected_targets
        return len(names) == 1 and names[0] in ctx.observed.registry_for(names[0])

    def execute(self, ctx: TargetContext) -> None:
        ctx.app.open_direct_messages(ctx.selected_targets[0])


class CopyCommand(AlwaysAvailableContextualCommand, ViewCommand, declared_name="copy"):
    help = "Copy name"

    def execute(self, ctx: TargetContext) -> None:
        ctx.app.copy_to_clipboard("\n".join(ctx.selected_targets))


class SortMembersCommand(SortCapable, ViewCommand, declared_name="sort"):
    help = "Sort members"

    def available(self, ctx: TargetContext) -> bool:
        names = ctx.selected_targets
        return len(names) == 1 and self.available_for_channel(names[0], ctx)

    def execute(self, ctx: TargetContext) -> None:
        self.execute_sort(ctx.selected_targets[0], ctx)

    def available_for_channel(self, channel: str, ctx) -> bool:
        """A channel the observed sidebar lists can be sorted; the shared model answers it,
        so every frontend's catalog reads it without the Textual sidebar."""
        return channel in ctx.observed.sidebar.channels.rows

    def execute_sort(self, channel: str, ctx) -> None:
        ctx.app.open_channel_sort(channel)


class CloseViewCommand(ViewCommand, declared_name="close_view"):
    help = "Close view"

    def available(self, ctx: TargetContext) -> bool:
        return (
            not ctx.targets and ctx.has_closable_session()
        )

    def execute(self, ctx: TargetContext) -> None:
        ctx.app.close_session(ctx.mode)


@dataclass(frozen=True)
class TargetSuggestion(SlashCommand):
    choice: ContextualCommand
    context: TargetContext
    hint = None

    @property
    def help(self) -> str:
        return self.choice.label(self.context)

    @property
    def command(self) -> str:
        return self.choice.command

    @classmethod
    def parse(cls, arguments: str) -> Self:
        raise ValueError("Target suggestions are projections of existing declarations")

    def parse_arguments(self, arguments: str) -> Self:
        return type(self)(self.choice.parse_arguments(arguments), self.context)

    async def apply(self, conversation: ConversationCommands) -> bool:
        return await self.choice.apply(conversation, self.context)
