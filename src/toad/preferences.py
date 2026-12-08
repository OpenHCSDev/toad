"""The user's settings: their declarations, the state that holds them, and the file.

Each setting is a dataclass field. Its type and `Annotated` metadata say what
it holds, what it is called, which values it accepts and what the app does when
it changes; the string after it is its help. `SavedSettings` keeps the values in
one ObjectState and saves them to `toad.json`.
"""

from __future__ import annotations

import asyncio
import builtins
import json
from functools import cached_property
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, cast
from uuid import uuid4

from agent_comms.display_order import CreatedThreadSort, ThreadSort
from agent_comms.nominal.field_codec import FieldCodec, WireName
from agent_comms.registry.agent_settings_wire import (
    AgentSettingsScope,
    ChannelSettingsScope,
    ProjectSettingsScope,
)
from agent_comms.registry.roster_visibility import RosterVisibility
from agent_comms.storage.locked_store import FilesRequest
from agent_comms.storage.typed_table import ExternalStore
from annotated_types import Ge, Le, MinLen
from objectstate import DottedFieldPath, ObjectState, ObjectStateRegistry, mark_ui_hidden_config, set_base_config_type
from objectstate.lazy_factory import LazyDataclassFactory
from pydantic import JsonValue
from python_introspect import AnnotatedDataclassValidationMixin, FieldLabel

from toad import atomic, paths
from toad import setting_effects as effects
from formbridge.forms.declared_fields import DeclaredField, FieldPath, FormPage, Multiline
from toad.client.presentation_budget import PresentationBudget
from toad.core.link_context_changed import CoreEventStream
from toad.core.preference_events import PreferenceChanged
from toad.hint_labels import HintLabels, NextLetterHintLabels
from toad.key_modes import KeyMode, Standard
from toad.keymap import Keymap
from toad.message_rows import IrcMessageStyle, WireMessageStyle
from toad.patch import DiffSettings
from toad.setting_choices import (
    AlwaysSessionBar,
    HiddenUnreadCount,
    HorizontalSwitchToastLayout,
    BlurNotification,
    ColumnAlignment,
    CompactInputBox,
    Expansion,
    InputBox,
    FailExpansion,
    LoadingStyle,
    LeftColumnAlignment,
    NavigationBarPosition,
    NotificationPolicy,
    PulseLoading,
    SwitchToastLayout,
    SchemeName,
    Scrollbar,
    SessionBar,
    ShownUnreadCount,
    UnreadCount,
    TopNavigationBar,
)
from toad.setting_declarations import (
    AgentLayerSection,
    Effect,
    FamilyChoices,
    SettingsDeclaration,
)
from toad.sourced_state import SourcedState, WholeState
from toad.client.message_files import FilePicker, WindowFilePicker
from toad.client.prompt_composer import PromptSettingEffects
from toad.terminal_origin import TerminalLayout
from toad.version import CheckedVersionMonitor, VersionMonitor


@dataclass(frozen=True)
class InputSettings(SettingsDeclaration, scopes=(AgentSettingsScope,)):
    box: Annotated[
        type[InputBox], FieldLabel("Layout"), FamilyChoices(InputBox),
        PromptSettingEffects.apply_input_layout,
    ] = CompactInputBox
    """Normal draws a padded border around the prompt. Compact keeps it flush with the conversation. Flush also removes the spacing around the label and the info bar."""

    placeholder: Annotated[str, FieldLabel("Placeholder"), PromptSettingEffects.apply_input_text] = (
        "How can I help you today?"
    )
    """Text shown in the empty prompt of an agent session."""

    agent_symbol: Annotated[
        str, FieldLabel("Message symbol"), MinLen(1), PromptSettingEffects.apply_input_text,
    ] = "❯"
    """Shown before a one-line message to the agent."""

    multiline_symbol: Annotated[
        str, FieldLabel("Multi-line message symbol"), MinLen(1), PromptSettingEffects.apply_input_text,
    ] = "☰"
    """Shown before a message of several lines or one holding a code fence."""

    shell_symbol: Annotated[
        str, FieldLabel("Shell command symbol"), MinLen(1), PromptSettingEffects.apply_input_text,
    ] = "$"
    """Shown before a shell command."""

    file_picker: Annotated[
        type[FilePicker], FieldLabel("File picker"), FamilyChoices(FilePicker), WireName("file-picker"),
    ] = WindowFilePicker
    """What attaching a file to a message opens: the file dialog (on a phone, Android's chooser: files, photos or the camera) or the project path search."""

    delivery_preview: Annotated[
        bool, FieldLabel("Show delivery preview?"), PromptSettingEffects.apply_delivery_preview,
        WireName("delivery-preview"),
    ] = True
    """The rows above the prompt that list messages still submitting, queued or held at their recipients, with Send now. Disable to keep the history its full height: the info bar then shows only how many are held, and selecting it opens the queue."""


@dataclass(frozen=True)
class ViewUiSettings(SettingsDeclaration, scopes=(AgentSettingsScope,)):
    column: Annotated[bool, FieldLabel("Enable column?"), effects.conversation_layout] = False
    """Enable for a fixed column size. Disable to use the full screen width."""
    column_width: Annotated[
        int, FieldLabel("Width of the column"), Ge(40), effects.conversation_layout,
        WireName("column-width"),
    ] = 100
    """Width of the column if enabled. Minimum 40 characters."""
    column_alignment: Annotated[
        type[ColumnAlignment], FieldLabel("Column alignment"),
        FamilyChoices(ColumnAlignment), effects.conversation_layout,
        WireName("column-alignment"),
    ] = LeftColumnAlignment
    """Place the conversation column on the left, in the center, or on the right."""
    scrollbar: Annotated[
        type[Scrollbar],
        FieldLabel("Scrollbar"),
        FamilyChoices(Scrollbar),
        effects.conversation_layout,
    ] = Scrollbar.for_host()
    message_font_scale: Annotated[
        int,
        FieldLabel("Message text size (%)"),
        Ge(50),
        Le(200),
        effects.conversation_layout,
        WireName("message-font-scale"),
    ] = 100
    """Scale of message text in graphical views, from 50% to 200%."""


@dataclass(frozen=True)
class ConversationUiSettings(ViewUiSettings, scopes=(AgentSettingsScope,)):
    history_buffer_viewports: Annotated[
        int,
        FieldLabel("History buffer in message-area heights"),
        Ge(1),
        effects.history_buffer_viewports,
        WireName("history-buffer-viewports"),
    ] = PresentationBudget().buffer_viewports
    """Prepare and retain this distance on both sides of the reader. Memory and widget limits still apply."""
    input: Annotated[InputSettings, FieldLabel("Input box")] = field(
        default_factory=InputSettings
    )
    """The prompt you type messages and shell commands into."""
    message_style: Annotated[
        type[WireMessageStyle], FieldLabel("Bus message layout"), FamilyChoices(WireMessageStyle),
        effects.message_style, WireName("message-style"),
    ] = IrcMessageStyle
    """How a conversation tab first lays out bus messages; its toggle switches the open tab."""
    info_bar: Annotated[bool, FieldLabel("Enable info bar?"), effects.visibility, WireName("info-bar"),] = True
    """The info bar is the text below the prompt text area. Disable for more space."""
    status_line: Annotated[
        bool, FieldLabel("Show status line in the info bar?"), effects.visibility,
        WireName("status-line"),
    ] = True
    """The status line shows tokens and cost (not available in all agents)."""
    agent_title: Annotated[
        bool, FieldLabel("Show agent title the info bar?"), effects.visibility,
        WireName("agent-title"),
    ] = True
    """Disable for a little extras space."""
    throbber: Annotated[
        type[LoadingStyle], FieldLabel("Thinking animation"), FamilyChoices(LoadingStyle)
    ] = PulseLoading
    """Animation to show while waiting for the agent to respond"""
    prune_low_mark: Annotated[int, FieldLabel("Target lines"), Ge(100)] = 1500
    """Keep at least this many number of lines of conversation (minimum 100)."""
    prune_excess: Annotated[int, FieldLabel("Additional lines"), Ge(0)] = 1000
    """Start removing lines when the conversation has this number of lines more than the target (see 'Target lines')."""


@dataclass(frozen=True)
class UiSettings(ConversationUiSettings):
    wheel_scroll_rows: Annotated[
        int, FieldLabel("Rows per mouse wheel notch"), Ge(1), effects.wheel_scroll_rows,
        WireName("wheel-scroll-rows"),
    ] = 1
    """Vertical rows per wheel event in transcripts and sidebars. Increase for faster travel."""

    theme: Annotated[str, SchemeName(), effects.theme] = "wal"
    """wal follows pywal's palette in true colour. ANSI themes inherit your terminal palette."""

    key_mode: Annotated[
        type[KeyMode], FieldLabel("Keyboard mode"), FamilyChoices(KeyMode),
        effects.key_mode, WireName("key-mode"),
    ] = Standard
    """Opt in to modal prompts. Escape leaves Insert; Normal Enter never sends. Ctrl+Alt+X cancels a turn."""

    hint_labels: Annotated[
        type[HintLabels], FieldLabel("Hint labels"), FamilyChoices(HintLabels),
        WireName("hint-labels"),
    ] = NextLetterHintLabels
    """Show the next letter progressively, or the full assigned key at once."""

    keymap: Keymap = field(default_factory=Keymap)
    """Keyboard overrides, edited in the keybinding menu."""

    sessions_bar: Annotated[
        type[SessionBar],
        FieldLabel("Show sessions bar?"),
        FamilyChoices(SessionBar),
        effects.sessions_bar,
        WireName("sessions-bar"),
    ] = AlwaysSessionBar
    """When to show the sessions bar (tabs at top of screen)."""

    footer: Annotated[bool, FieldLabel("Enable footer?"), effects.visibility] = True
    """Disable the footer if you want additional room."""

    navigation_bar: Annotated[
        type[NavigationBarPosition], FieldLabel("Navigation bar"),
        FamilyChoices(NavigationBarPosition), effects.conversation_layout,
        WireName("navigation-bar"),
    ] = TopNavigationBar
    """Show the menu, history arrows and tabs above the conversation or below it."""

    switch_toast_layout: Annotated[
        type[SwitchToastLayout], FieldLabel("Tab-switch overlay layout"),
        FamilyChoices(SwitchToastLayout),
        WireName("switch-toast-layout"),
    ] = HorizontalSwitchToastLayout
    """Arrange previous and next tab history neighbors horizontally (left/right) or vertically (above/below)."""

    flash_duration: Annotated[float, FieldLabel("Flash duration"), Ge(0.5)] = 3.0
    """Default duration of flash messages (in seconds)"""

    auto_copy: Annotated[bool, FieldLabel("Automatic copy")] = True
    """Automatically copy text on selection?
    Doesn't apply to text areas (use ctrl+c to copy)."""






@dataclass(frozen=True)
class NotificationsSettings(SettingsDeclaration):
    system: Annotated[
        type[NotificationPolicy],
        FieldLabel("Show Toad notifications on your desktop?"),
        FamilyChoices(NotificationPolicy),
    ] = BlurNotification

    blink_title: Annotated[
        bool, FieldLabel("Blink terminal title when input is required?"), effects.blink_title
    ] = True

    enable_sounds: Annotated[bool, FieldLabel("Allow sound in notifications?")] = True

    turn_over: Annotated[bool, FieldLabel("Desktop notification when agent has finished?")] = True

    hide_low_severity: Annotated[
        bool, FieldLabel("Limit desktop notifications to warning and errors?")
    ] = True


@dataclass(frozen=True)
class ChannelListSettings(SettingsDeclaration, scopes=(ProjectSettingsScope, ChannelSettingsScope)):
    """Which threads a channel lists. The channel list's menu sets them for every channel; a
    channel's own menu, or its Settings page, sets them for that channel alone."""

    show_stopped: Annotated[
        bool, FieldLabel("Show stopped"), effects.sidebar_filters
    ] = True

    show_archived: Annotated[
        bool, FieldLabel("Show archived"), effects.sidebar_filters
    ] = False

    show_disconnected: Annotated[
        bool, FieldLabel("Show disconnected"), effects.sidebar_filters
    ] = True

    thread_sort: Annotated[
        type[ThreadSort],
        FieldLabel("Thread sort order"),
        FamilyChoices(ThreadSort),
        effects.sidebar_filters,
    ] = CreatedThreadSort


@dataclass(frozen=True)
class SidebarSettings(ChannelListSettings):
    hide: Annotated[bool, FieldLabel("Hide the sidebar when not in use?")] = False

    unread_counts: Annotated[
        type[UnreadCount],
        FieldLabel("Show unread counts?"),
        FamilyChoices(UnreadCount),
        # Re-asking for the sidebar re-presents its rows, the welcome entries and every
        # open tab, which is all three places a count appears. A second effect with the
        # same one-line body would be a copy of this one.
        effects.sidebar_filters,
        WireName("unread-counts"),
    ] = ShownUnreadCount
    """The number beside a channel, thread or tab. Hide it to spend those columns on the name."""


@mark_ui_hidden_config
@dataclass(frozen=True)
class SidebarArrangements(SettingsDeclaration):
    """Where each sidebar sits and how large it is, saved per terminal origin."""

    terminals: tuple[TerminalLayout, ...] = ()


@dataclass(frozen=True)
class AgentSettings(AgentLayerSection, scopes=(AgentSettingsScope,)):
    thoughts: Annotated[bool, FieldLabel("Agent thoughts"), effects.visibility] = True
    """Show agent's 'thoughts' in the conversation?"""


@dataclass(frozen=True)
class ToolsSettings(SettingsDeclaration, scopes=(AgentSettingsScope,)):
    expand: Annotated[
        type[Expansion], FieldLabel("Tool call expand"), FamilyChoices(Expansion)
    ] = FailExpansion
    """When should Toad expand tool calls?"""


@dataclass(frozen=True)
class ShellSettings(SettingsDeclaration):
    command: Annotated[str, FieldLabel("Shell command")] = "/bin/sh"
    """Command used to launch your shell on macOS.
    [bold]Note:[/] Requires restart."""

    command_start: Annotated[str, FieldLabel("Startup commands"), Multiline()] = 'PS1=""'
    """Command(s) to run on shell start."""

    warn_dangerous: Annotated[
        bool, FieldLabel("Warn against potentially destructive commands?")
    ] = True
    """If enabled, Toad will highlight potentially destructive commands that may modify the filesystem outside of the project directory.

    Note that false positive [i]and[/] false negatives are possible."""

    allow_commands: Annotated[str, FieldLabel("Shell command completions"), Multiline()] = (
        "python\ngit\nls\ncat\ncd\nmv\ncp\ntree\nrm\necho\nrmdir\nmkdir\ntouch\nopen\npwd\nnano\nhead\ntail"
    )
    """Commands offered as completions after explicitly entering shell mode with !. Typing a command name in an agent prompt does not enter shell mode."""

    directory_commands: Annotated[str, FieldLabel("Directory commands"), Multiline()] = (
        "cd\nrmdir"
    )
    """List of commands (one per line) which accept only a directory as their first argument (used in tab completion)."""

    file_commands: Annotated[str, FieldLabel("File commands"), Multiline()] = "cat"
    """List of commands (one per line) which accept only a non-directory as their first argument (used in tab completion)."""


@dataclass(frozen=True)
class LauncherSettings(SettingsDeclaration):
    agents: Annotated[str, FieldLabel("Agents to show in the launcher"), Multiline()] = ""


@dataclass(frozen=True)
class StatisticsSettings(SettingsDeclaration):
    allow_collect: Annotated[
        bool, FieldLabel("Allow collection of anonymous usage data?")
    ] = True
    """Toad can collect basic usage data (number of installs, OS version, agents used, session length etc). This information is associated with a randomly generated UUID (see it in /about:toad) and contains no personal information.

    Collecting this information will help me (Will McGugan) convince big tech to take this project seriously. I would appreciate if you left this on, but it is entirely up to you."""

    async def collect(self, operation: Callable[[], Awaitable[None]]) -> None:
        if self.allow_collect:
            await operation()


@dataclass(frozen=True)
class UpdateSettings(SettingsDeclaration):
    check: Annotated[bool, FieldLabel("Check for a newer Toad at startup?")] = True
    """A second after it starts, Toad fetches the latest release's version from batrachian.ai and says when a newer one is out."""

    def monitor(self) -> VersionMonitor:
        """The version monitor this setting asks for, decoded once when Toad starts."""
        return CheckedVersionMonitor() if self.check else VersionMonitor()


INTERFACE = FormPage("Interface")
"""How Toad looks and responds: layout, input box, sidebar, notifications and diffs."""

SESSIONS = FormPage("Agents and shell")
"""What Toad does in a session: agent output, tool calls, the shell, the launcher and usage data."""


@dataclass(frozen=True)
class ToadSettings(SettingsDeclaration):
    anon_id: str = field(default="", metadata={"ui_hidden": True})
    """Anonymous installation ID"""

    ui: Annotated[UiSettings, FieldLabel("Interface"), INTERFACE] = field(
        default_factory=UiSettings
    )
    """The following settings allow you to customize the look and feel of the User Interface."""

    notifications: Annotated[
        NotificationsSettings, FieldLabel("Notifications"), INTERFACE
    ] = field(default_factory=NotificationsSettings)
    """Customize how Toad displays notifications"""

    sidebar: Annotated[SidebarSettings, FieldLabel("Sidebar"), INTERFACE] = field(
        default_factory=SidebarSettings
    )
    """Customize how the sidebar is displayed."""

    layout: SidebarArrangements = field(default_factory=SidebarArrangements)
    """Sidebar placements saved as they are moved and resized."""

    agent: Annotated[AgentSettings, FieldLabel("Agent"), SESSIONS] = field(
        default_factory=AgentSettings
    )
    """How agents show here, then what Core's agent settings hold for the same scope."""

    tools: Annotated[ToolsSettings, FieldLabel("Tool calls"), SESSIONS] = field(
        default_factory=ToolsSettings
    )
    """Customize how Toad displays agent tool calls"""

    shell: Annotated[ShellSettings, FieldLabel("Shell"), SESSIONS] = field(
        default_factory=ShellSettings
    )
    """Customize shell interactions."""

    diff: Annotated[DiffSettings, FieldLabel("Diff view"), INTERFACE] = field(
        default_factory=DiffSettings
    )
    """Customize how diffs are displayed."""

    launcher: Annotated[LauncherSettings, FieldLabel("Launcher settings"), SESSIONS] = field(
        default_factory=LauncherSettings, metadata={"ui_hidden": True}
    )
    """Customize the launcher"""

    statistics: Annotated[StatisticsSettings, FieldLabel("Data collection"), SESSIONS] = field(
        default_factory=StatisticsSettings
    )
    """Preferences regarding data collection."""

    updates: Annotated[UpdateSettings, FieldLabel("Updates"), SESSIONS] = field(
        default_factory=UpdateSettings
    )
    """Whether Toad looks for a newer release."""


# ObjectState refuses to hold any object until a process-wide root type is
# named (ObjectState issue #44).
set_base_config_type(ToadSettings)

SETTINGS = FieldPath(ToadSettings)
"""Names a setting: `SETTINGS.sidebar.hide`."""


def raise_save_error(error: atomic.AtomicWriteError) -> None:
    raise error


def no_effect(field: DeclaredField) -> None:
    """Settings held outside an app change nothing but themselves."""


def scope_label(scope_id: str | None) -> str:
    """The plain name of the scope a provenance answer names."""
    return AgentSettingsScope.parse(scope_id or "").label


class GlobalSettingsState(WholeState):
    """The global settings: what every project, channel and thread follows until it holds its
    own value. It is the top of the scope chain the Settings panel draws."""

    def source_text(self, path: str) -> str:
        return "Global setting"

    def is_field_marked(self, path: str, changed: bool) -> bool:
        """At Global scope, mark only fields changed since the last save."""
        return changed


@dataclass(frozen=True)
class ScopeSettingsDocument:
    scope: str
    values: dict[str, JsonValue]


class ScopeSettings(SourcedState):
    """One scope's explicit values; unassigned fields follow the scope above it. A setting no
    project, channel or thread may hold is the global one: writing it here writes global."""

    def __init__(self, scope: AgentSettingsScope, parent: ObjectState,
                 global_settings: SavedSettings) -> None:
        self.scope, self.global_settings = scope, global_settings
        self.path = global_settings.path().parent / "scopes" / f"{scope.scope_id.replace(scope.separator, '.')}.json"
        super().__init__(self.lazy_settings_type(global_settings)(), scope_id=scope.scope_id,
                         parent_state=parent)
        if self.path.exists():
            document = FieldCodec.decode(ScopeSettingsDocument, FieldCodec.parse(self.path.read_text("utf-8")))
            if document.scope != scope.scope_id:
                raise ValueError(f"{self.path} holds the settings of {document.scope!r}, not {scope.scope_id!r}")
            for path, encoded in document.values.items():
                if path not in self.editable_paths:
                    raise ValueError(f"{path} cannot be set for {scope.label}")
                setting = self.field(path)
                setting.edit(FieldCodec.decode(setting.annotation, encoded))
        self.mark_saved()
        # Registered under its scope id, a change above it reaches it: Core's scope ids nest
        # ("project::p" holds "project::p::channel::c"), as ObjectState's scopes do.
        ObjectStateRegistry.register(self)
        self.on_state_changed(self.save_changes)
        self.on_state_changed(self.apply_app_effects)

    @property
    def defaults(self) -> ObjectState:
        return self.global_settings.state

    @staticmethod
    def lazy_settings_type(global_settings: SavedSettings) -> type:
        """The settings tree as a scope holds it, every field following the scope above until
        this one sets it: made once per settings class."""
        return LazyDataclassFactory.make_lazy_simple(type(global_settings.state.object_instance))

    @cached_property
    def editable_paths(self) -> frozenset[str]:
        return frozenset(path.value for path in self.parameter_structure.leaf_paths()
                         if self.admits(path.value))

    def admits(self, path: str) -> bool:
        if path not in self.parameters:
            return False
        field = self.field(path)
        owner = field.owner_type
        return (issubclass(owner, SettingsDeclaration)
                and owner.admits_field(field.path.field_name, self.scope))

    @cached_property
    def global_paths(self) -> frozenset[str]:
        """The settings this scope shows but may not hold: they apply everywhere."""
        return frozenset(path.value for path in self.parameter_structure.leaf_paths()) - self.editable_paths

    def source_text(self, path: str) -> str:
        if path in self.global_paths:
            return "Global setting · applies everywhere"
        if self.parameters[path] is not None:
            return f"Override for {self.scope.label}"
        scope_id, _owner = self.get_provenance(path)
        return f"Inherited from {scope_label(scope_id)}"

    def update_parameter(self, param_name: str, value: object) -> set[str]:
        if param_name in self.global_paths:
            changed = self.defaults.update_parameter(param_name, value)
            self.global_settings.save_sync()
            return changed
        if param_name not in self.editable_paths:
            raise ValueError(f"{param_name} cannot be set for {self.scope.label}")
        return super().update_parameter(param_name, value)

    def reset_parameter(self, param_name: str) -> None:
        if param_name in self.global_paths:
            self.defaults.reset_parameter(param_name)
            self.global_settings.save_sync()
            return
        super().reset_parameter(param_name)

    def changed_fields(self, paths: set[str]):
        """Each changed setting this scope may hold, with the effect its change has."""
        for path in sorted(paths & self.editable_paths):
            setting = self.field(path)
            if (effect := setting.metadata(Effect)) is not None:
                yield effect, setting

    def apply_app_effects(self, paths: set[str]) -> None:
        """A value this scope holds changed: what it does to the whole app happens now,
        whether or not a view of this scope is open."""
        applied: set[object] = set()
        for effect, setting in self.changed_fields(paths):
            if (key := effect.batch_key(setting)) not in applied:
                applied.add(key)
                effect.apply_in_scope(setting, self.global_settings.applied)

    def save_changes(self, paths: set[str]) -> None:
        if not paths:
            return
        values = {path: FieldCodec.encode(value, self.field(path).annotation)
                  for path, value in self.get_current_values().items()
                  if path in self.editable_paths and value is not None}
        text = json.dumps(FieldCodec.encode(ScopeSettingsDocument(self.scope.scope_id, values)),
                          indent=2, allow_nan=False)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        atomic.write(str(self.path), text)
        self.mark_saved()

    def close(self) -> None:
        self.off_state_changed(self.save_changes)
        self.off_state_changed(self.apply_app_effects)
        ObjectStateRegistry.unregister(self)


class SavedSettings(ExternalStore):
    """The settings in use, the file they are saved in, and what a change does.

    One ObjectState holds the values. `current` is the typed tree to read from,
    `set` and `toggle` change one setting, and the settings form edits the same
    state. `toad.json` holds every setting the user has set, including one that
    equals its default, and no others.
    """

    def __init__(
        self,
        raw: object = None,
        *,
        root: type[ToadSettings] = ToadSettings,
        applied: Callable[[DeclaredField], None] = no_effect,
        report_error: Callable[[atomic.AtomicWriteError], None] = raise_save_error,
    ) -> None:

        raw = {} if raw is None else raw
        self.root = FieldPath(root)
        self.state = GlobalSettingsState(FieldCodec.decode(root, raw), scope_id="")
        self.in_file = frozenset(self.keys_held("", raw))
        self.user_set = set(self.in_file)
        self.applied, self.report_error = applied, report_error
        self.events = CoreEventStream(self)
        self.save_lock = asyncio.Lock()
        self.open_edits: list[Callable[[], None]] = []
        self.state.on_resolved_changed(self.changed)

    # The values.

    @property
    def current(self) -> ToadSettings:
        return self.state.to_object()

    def set(self, path: FieldPath, value: object) -> None:
        setting = path.bind(self.state)
        setting.edit(value)
        self.user_set.add(setting.path)

    def toggle(self, path: FieldPath) -> None:
        setting = path.bind(self.state)
        setting.edit(not setting.value)

    # The scope chain: Global is this state; each project, channel and thread is a layer.

    @cached_property
    def opened_scopes(self) -> dict[AgentSettingsScope, ScopeSettings]:
        """Each project, channel and thread layer opened, by scope. Every scope whose
        settings are saved opens with the settings: a listing may need its values before any
        view of it does (a channel's own filters)."""
        opened: dict[AgentSettingsScope, ScopeSettings] = {}
        self.opened_scopes = opened
        directory = self.path().parent / "scopes"
        for path in sorted(directory.glob("*.json")):
            document = FieldCodec.decode(ScopeSettingsDocument, FieldCodec.parse(path.read_text("utf-8")))
            self.scope_settings(AgentSettingsScope.parse(document.scope).ancestry())
        return opened

    def prepare_scope_settings(self) -> None:
        """Set up, once, what every scope's settings are built from: its lazy settings class,
        each nested one, and their annotations, which the first instance validates against.
        That is class setup (190 ms on a phone's speed), and unprepared it was paid by the
        first view the reader opened."""
        ScopeSettings.lazy_settings_type(self)()

    def scope_settings(self, scopes: tuple[AgentSettingsScope, ...]) -> SourcedState:
        """The layer of the last scope in a chain from Global down, each layer above it opened
        first."""
        state: SourcedState = self.state
        for scope in scopes[1:]:
            if (layer := self.opened_scopes.get(scope)) is None:
                layer = self.opened_scopes[scope] = ScopeSettings(scope, state, self)
            state = layer
        return state

    def resolved_scope_settings(self, scopes: tuple[AgentSettingsScope, ...]) -> SourcedState:
        """The deepest opened layer in ``scopes``, falling back to Global without allocating."""
        opened = self.opened_scopes
        for scope in reversed(scopes[1:]):
            if scope in opened:
                return opened[scope]
        return self.state

    @staticmethod
    def visibility(state: ObjectState) -> RosterVisibility:
        """Which threads a channel list resolved at ``state`` shows."""
        return RosterVisibility(
            bool(SETTINGS.sidebar.show_stopped.bind(state).value),
            bool(SETTINGS.sidebar.show_archived.bind(state).value),
            bool(SETTINGS.sidebar.show_disconnected.bind(state).value),
        )

    def roster_visibility(self) -> RosterVisibility:
        """Which threads Core lists for the sidebar: every one some scope shows, since each
        channel then lists only what its own filters show."""
        shown = [self.visibility(state) for state in (self.state, *self.opened_scopes.values())]
        return RosterVisibility(
            any(each.stopped for each in shown),
            any(each.archived for each in shown),
            any(each.disconnected for each in shown),
        )

    @staticmethod
    def thread_sort_order(state: ObjectState) -> type[ThreadSort]:
        """The thread sort order resolved at ``state``."""
        return cast(type[ThreadSort], SETTINGS.sidebar.thread_sort.bind(state).value)

    # The sidebar arrangement store (ArrangementStore): one setting owns every terminal's
    # saved sidebar placements, and SidebarLayout reads and writes it only through these.

    def current_terminals(self):
        return self.current.layout.terminals

    def store_terminals(self, terminals) -> None:
        self.set(SETTINGS.layout.terminals, terminals)

    def _apply_fields(self, fields: Iterable[DeclaredField]) -> None:
        seen: set[object] = set()
        for setting in fields:
            if (effect := setting.metadata(Effect)) is None:
                continue
            key = effect.batch_key(setting)
            if key not in seen:
                seen.add(key)
                self.applied(setting)

    def changed(self, changed: builtins.set[str]) -> None:

        matched = [
            DeclaredField(self.state, path)
            for path in self.state.parameter_structure.leaf_paths()
            if any(path.contains_path(name) for name in changed)
        ]
        for setting in matched:
            self.user_set.add(setting.path)
        self._apply_fields(matched)
        for setting in matched:
            self.events.publish(PreferenceChanged(setting))

    def discard(self) -> None:
        """Go back to what the file holds."""
        self.state.restore_saved()
        self.user_set = set(self.in_file)

    # The file.

    @classmethod
    def path(cls) -> Path:
        return paths.get_config() / "toad.json"

    @classmethod
    def practice_opening(cls, files: FilesRequest, directory: Path) -> None:
        """An install must leave settings that this runtime can open.

        Planned reconciliation skips a file its carry will rewrite; the same
        opening check runs against the carried copy before live cutover.
        """
        resource, = cls.resources(files)
        path = files.location(resource)
        if path.exists():
            FieldCodec.decode(ToadSettings, FieldCodec.parse(path.read_text("utf-8")))

    def saved_keys(self, path: str) -> list[tuple[DottedFieldPath, str]]:
        """Each setting or group directly below `path`, with its key in the file.

        They share one owner record, so its class is resolved once for the level: resolving
        it again per field cost every launch 0.04 s of value resolution for the keys alone.
        """
        below = self.state.direct_parameter_paths(path)
        if not below:
            return []
        owner = DeclaredField(self.state, below[0]).owner_type
        keys = {declaration.name: key for declaration, key in FieldCodec.record_fields(owner)}
        return [(field, keys[field.field_name]) for field in below]

    def keys_held(self, path: str, raw: object) -> list[DottedFieldPath]:
        """The settings and groups a document read from the file has a key for."""
        if not isinstance(raw, dict):
            return []
        held = []
        for below, key in self.saved_keys(path):
            if key in raw:
                held += [below, *self.keys_held(below.value, raw[key])]
        return held

    def kept(self, path: str) -> dict[str, JsonValue]:
        """The part of the whole encoded tree that belongs in the file."""
        document: dict[str, JsonValue] = {}
        for below, key in self.saved_keys(path):
            if self.state.has_parameter_descendants(below.value):
                part = self.kept(below.value)
                if part or below in self.user_set:
                    document[key] = part
            elif below in self.user_set:
                field = DeclaredField(self.state, below)
                value = field.value
                field.validate(value)
                document[key] = FieldCodec.encode(value, field.annotation)
        return document

    def document(self) -> dict[str, JsonValue]:
        return self.kept("")

    @property
    def json(self) -> str:
        return json.dumps(self.document(), indent=4, allow_nan=False)

    @property
    def unsaved(self) -> bool:
        return self.state.is_raw_dirty or self.user_set != self.in_file

    def write(self, text: str) -> bool:
        try:
            atomic.write(str(self.path()), text)
        except atomic.AtomicWriteError as error:
            self.report_error(error)
            return False
        return True

    def written(self, text: str) -> None:
        """The file now holds this text; edits made while it was written stay unsaved."""
        if self.json == text:
            self.state.mark_saved()
            self.in_file = frozenset(self.user_set)

    def save_sync(self, force: bool = False) -> None:
        """Write now, before returning; what an open settings form holds is written too."""
        for commit in self.open_edits:
            commit()
        if force or self.unsaved:
            text = self.json
            if self.write(text):
                self.written(text)

    async def save(self, force: bool = False) -> None:
        for commit in self.open_edits:
            commit()
        async with self.save_lock:
            if force or self.unsaved:
                text = self.json
                if await asyncio.to_thread(self.write, text):
                    self.written(text)

    async def save_before_exit(self, exit: Callable[[], None]) -> None:
        """The app closes only when the file holds the settings in use."""
        await self.save()
        if not self.unsaved:
            exit()

    def apply_all(self) -> None:
        """Bring a starting app in line with every setting, firing each shared `Effect` once."""
        self._apply_fields(
            DeclaredField(self.state, path)
            for path in self.state.parameter_structure.leaf_paths()
        )

    def ensure_installation(self) -> bool:
        if self.current.anon_id:
            return False
        self.set(self.root.anon_id, str(uuid4()))
        self.save_sync()
        return True
