"""One declared destination owner for row activation, menus and navigation."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import ClassVar

from agent_comms.messaging.channel_targets import ChannelSelection, CommandTarget, PersonalChannelTarget
from agent_comms.messaging.channel_targets import ChannelTarget as CoreChannelTarget
from agent_comms.messaging.channel_targets import ThreadTarget as CoreThreadTarget
from agent_comms.messaging.display_references import ThreadNames
from agent_comms.registry.agent_settings_wire import (
    AgentOnlySettingsScope,
    AgentSettingsScope,
    ChannelSettingsScope,
    GlobalSettingsScope,
    SettingsScopeContext,
    ThreadSettingsScope,
)
from agent_comms.registry.thread_identity import ThreadIncarnation

from metaclass_registry.declared_family import DeclaredFamily
from toad.client.connection import Observing
from toad.client.sidebar_thread_identity import SidebarThreadIdentity
from toad.client.referenced_core import LIVE_REGISTRY_READ, PrefetchedRegistryRead, RegistryRead
from toad.constants import ALL_COMMS_TARGET, WELCOME
from toad.client.conversation import (
    ChannelConversation,
    ConversationKind,
    DmConversation,
    IrcConversation,
    PersonalConversation,
)
from toad.core.link_context_changed import CoreEvent
from toad.navigation_context import (
    NavigationContext,
    NavigationDestination,
    NavigationOwner,
)
from toad.sidebar_contracts import TargetRows
from toad.target_commands import TargetContext
from toad.work_preparation import PreparationRuntime
from toad.thread_identity import NoThreadIdentity, SessionIdentity


@dataclass(frozen=True)
class NavigationTarget(DeclaredFamily, NavigationDestination, affix="Target"):
    name: str

    expanded_by_default: ClassVar[bool] = False

    @classmethod
    def named(cls, name: str) -> NavigationTarget:
        """Adapt Core's decoded wire identity to its frontend destination."""
        match CommandTarget.named(name):
            case CoreChannelTarget(name=name):
                return channel_target(name)
            case CoreThreadTarget(name=name):
                return ThreadTarget(name)
        raise TypeError("Expected a named channel or thread target")

    def menu_context(self, sidebar, *, channel: ChannelSelection, mode_name=None):
        navigation = sidebar.app.workspace_sessions.navigation_owner().navigation_context
        return TargetContext(sidebar.app, sidebar.model_state.observed, CommandTarget.named(self.name),
                             navigation.actor, sidebar.app.project_dir, mode_name, channel,
                             settings_context=navigation.settings_context)

    def configuration_contexts(self, view):
        """A destination without a configurable subject supplies no command context."""
        return ()

    def settings_context(self, view) -> SettingsScopeContext:
        """A destination without channel ancestry reads the global root."""
        return SettingsScopeContext.global_only()

    def settings_target(self, view) -> tuple[AgentSettingsScope, str]:
        """The settings scope for this destination (Global by default)."""
        return (GlobalSettingsScope(), "")

    def matches(self, target: NavigationTarget) -> bool:
        """Different opening behaviors may display the same sidebar address."""
        return self.name == target.name

    def rows_in[Row](self, group: TargetRows[Row]) -> tuple[Row, ...]:
        return group.rows_for_target(self.name)


@dataclass(frozen=True)
class SelectTarget(CoreEvent):
    target: NavigationTarget


@dataclass(frozen=True)
class NoTarget(NavigationTarget):
    name: str = field(default="", init=False)

    def selected(self, owner: NavigationOwner) -> None:
        pass

    def matches(self, target: NavigationTarget) -> bool:
        return False

    def rows_in[Row](self, group: TargetRows[Row]) -> tuple[Row, ...]:
        return ()

    async def open(self, context: NavigationContext) -> str:
        return context.owner_mode


class SessionTarget(NavigationTarget):
    async def open(self, context: NavigationContext) -> str:
        app = context.app
        destination = context.owner_mode if app.session_navigation.session_details(context.owner_mode) else app.tab_order.home
        if app.selected_mode != destination:
            await app.select_session(destination)
        return app.selected_mode


class ConfigurationTarget:
    """Named thread and history destinations borrow Core's configuration membership."""

    @abstractmethod
    def configuration_subjects(self, view): ...

    def configuration_contexts(self, view):
        targets = self.configuration_subjects(view)
        navigation = view.navigation_context
        return tuple(TargetContext(view.app,
                                   view.app.coordination_access.observing(view.coordination_root),
                                   subject, navigation.actor, navigation.project_path, navigation.owner_mode,
                                   settings_context=navigation.settings_context)
                     for subject in targets)


class ThreadScopedSettings:
    """Thread and DM destinations resolve Core agent settings at their thread scope."""

    name: str

    def settings_context(self, view) -> SettingsScopeContext:
        return view.settings_parent_context

    def settings_target(self, view) -> tuple[AgentSettingsScope, str]:
        checkout = view.view_project()
        project = (
            checkout.path.name
            if checkout is not None
            else Path(view.navigation_context.project_path).name
        )
        scope: AgentSettingsScope = (
            ThreadSettingsScope(project, self.name)
            if project
            else AgentOnlySettingsScope(self.name)
        )
        return (scope, view.configuration_context.selected.context_channel)


class ConfiguredNavigationTarget(ConfigurationTarget, NavigationTarget, declared_name=None):
    """Navigation target that owns configuration."""


class ThreadTarget(ThreadScopedSettings, ConfiguredNavigationTarget):

    def configuration_subjects(self, view):
        return view.thread_identity.configuration_targets()

    async def open(self, context: NavigationContext) -> str:
        return await context.app.thread_navigation.open(
            owner_mode=context.owner_mode, project_path=context.project_path, target=self,
            settings_context=context.settings_context,
        )

    async def incarnation_in(
        self,
        preparation: PreparationRuntime,
        observed: Observing,
        open_names: tuple[str, ...] = (),
    ) -> tuple[ThreadIncarnation, RegistryRead]:
        """A name names a thread by its current birth, read once alongside open-thread names."""
        name = self.name
        snapshot = await preparation.run_thread(lambda: observed.registry_for(name, *open_names))
        return snapshot.require(name).incarnation, PrefetchedRegistryRead(snapshot)


@dataclass(frozen=True)
class KnownThreadTarget(ThreadTarget):
    """A thread already drawn: its row holds the birth, so opening it asks Core nothing before
    its tab shows; the tab's own read confirms the birth behind the loading view."""

    incarnation: ThreadIncarnation

    async def incarnation_in(
        self,
        preparation: PreparationRuntime,
        observed: Observing,
        open_names: tuple[str, ...] = (),
    ) -> tuple[ThreadIncarnation, RegistryRead]:
        return self.incarnation, LIVE_REGISTRY_READ


class HistoryRoute:
    """A route declaration serves one conversation kind through `NavigationTarget`'s family."""

    @classmethod
    @abstractmethod
    def for_name(cls, name: str) -> HistoryTarget: ...


class HistoryTarget(HistoryRoute, ConfiguredNavigationTarget):

    def configuration_subjects(self, view):
        return (view.conversation.retained_target(),)

    @classmethod
    def for_name(cls, name: str) -> HistoryTarget:
        return cls(name)

    @classmethod
    def for_conversation(cls, conversation: ConversationKind,
                         references: ThreadNames) -> HistoryTarget:
        kind = type(conversation)
        matches = [member for member in HistoryRouted.members_with(HistoryRouted)
                   if member.history_kind is kind]
        if len(matches) != 1:
            raise KeyError(kind)
        return matches[0].for_name(conversation.navigation_name(references))


class HistoryRouted(HistoryTarget, declared_name=None):
    """Routed destinations supply their kind; the intermediate is not a destination."""

    history_kind: ClassVar[type[ConversationKind]]

    def prepare(self, source, me):
        """Resolve opening intent through Core before retaining a stable conversation key."""
        return self.history_kind.resolve(source, me, self.name)

    async def open(self, context: NavigationContext) -> str:
        return await context.app.session_navigation.history(
            project_path=context.project_path, route=self,
            settings_context=context.settings_context,
        )


class ChannelLike:
    """Shared channel-row capability; consumers never enumerate row kinds."""

    def menu_context(self, sidebar, **kwargs):
        navigation = sidebar.app.workspace_sessions.navigation_owner().navigation_context
        return TargetContext(sidebar.app, sidebar.model_state.observed, CommandTarget.named(self.name),
                              navigation.actor, sidebar.app.project_dir,
                              settings_context=navigation.settings_context)


class HistoryChannelTarget(ChannelLike, HistoryRouted, declared_name=None):
    """Channel-like target routed through history."""


@dataclass(frozen=True)
class FeedTarget(HistoryChannelTarget):
    name: str = field(default=ALL_COMMS_TARGET, init=False)
    history_kind = IrcConversation
    expanded_by_default = True

    @classmethod
    def for_name(cls, name: str):
        return cls()

class ChannelTarget(HistoryChannelTarget):
    history_kind = ChannelConversation

    def catalog_context(self, view) -> SettingsScopeContext:
        observed = view.app.coordination_access.observing(view.coordination_root)
        return observed.sidebar.observation.require_snapshot().scope_context

    def settings_context(self, view) -> SettingsScopeContext:
        return self.catalog_context(view).for_channel(self.name)

    def settings_target(self, view) -> tuple[AgentSettingsScope, str]:
        return (view.configuration_context.selected, "")


class DirectTarget(ThreadScopedSettings, HistoryRouted):
    history_kind = DmConversation

    def selected(self, owner: NavigationOwner) -> None:
        owner.remember_direct_target(self)


class PersonalTarget(ChannelTarget):
    """A thread's own channel."""

    history_kind = PersonalConversation

    def settings_context(self, view) -> SettingsScopeContext:
        return replace(self.catalog_context(view), selected=ChannelSettingsScope(self.name))


def channel_target(name: str) -> NavigationTarget:
    """The aggregate name's canonical destination, chosen at row construction."""
    if name == ALL_COMMS_TARGET:
        return FeedTarget()
    match CommandTarget.named(name):
        case PersonalChannelTarget():
            return PersonalTarget(name)
    return ChannelTarget(name)


class ThreadViewNavigation:
    """A view showing one thread navigates as that thread: its target is the thread, and
    what it opens attaches to the view's own tab, in its project, acting as the thread.
    Textual's `MainScreen` and Qt's `QtThreadView` both inherit this, so a thread's
    configuration actions (model, thinking level, service tier) reach both."""

    @property
    @abstractmethod
    def navigation_mode(self) -> str:
        """The tab this view is."""

    @property
    def navigation_target(self):
        return self.thread_identity.navigation_target(ThreadTarget, NoTarget)

    @property
    def navigation_context(self) -> NavigationContext:
        return NavigationContext(self.app, self.navigation_mode, self.project_path,
                                 self.thread_identity.thread_name(),
                                 settings_context=self.navigation_target.settings_context(self))


class ConversationViewNavigation:
    """A conversation tab (a channel's history) navigates as its conversation: its target is
    the conversation's history destination, and what it opens attaches to home (no session
    owns the tab). Textual's `CommsChatView` and Qt's `ConversationView` both inherit this, so
    a channel's configuration actions reach both."""

    @property
    def navigation_target(self):
        names = self.app.coordination_access.observation.observed().sidebar.observation.thread_names()
        return HistoryTarget.for_conversation(self.conversation, names)

    @property
    def sidebar_thread_identity(self) -> SessionIdentity:
        """Describe the conversation's declared peer, independently of its history reader."""
        references = self.app.coordination_access.observation.observed().sidebar.observation.thread_names()
        return next((references.thread(thread).read(SidebarThreadIdentity(self.coordination_root))
                     for thread in self.conversation.sidebar_threads()), NoThreadIdentity())

    @property
    def sidebar_relationship_identity(self):
        return self.conversation.relationship_identity(
            self.coordination_root, self.sidebar_thread_identity,
        )

    @property
    def navigation_context(self) -> NavigationContext:
        return NavigationContext(self.app, WELCOME, self.project_path,
                                 self.thread_identity.thread_name(),
                                 settings_context=self.navigation_target.settings_context(self))
