from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Annotated

from agent_comms.messaging.display_order import CreatedThreadSort, ThreadSort
from agent_comms.nominal.declared_choice import DeclaredChoice, TitledChoice
from agent_comms.nominal.field_codec import WireName
from agent_comms.registry.agent_settings_wire import (
    AgentSettingsScope,
    ChannelViewSettingsScope,
    ProjectSettingsScope,
)
from annotated_types import Ge, Le, MinLen
from objectstate import mark_ui_hidden_config
from python_introspect import FieldLabel
from toad import setting_effects as effects
from toad.client.message_files import FilePicker, WindowFilePicker
from toad.client.presentation_budget import PresentationBudget
from toad.client.prompt_composer import PromptSettingEffects
from toad.client.view_layout import SurfaceViewFollower
from toad.key_modes import KeyMode, Standard
from toad.keymap import Keymap
from toad.message_rows import IrcMessageStyle, WireMessageStyle
from toad.patch import DiffSettings
from toad.setting_choices import (
    AlwaysSessionBar,
    BlurNotification,
    ColumnAlignment,
    CompactInputBox,
    Expansion,
    FailExpansion,
    HorizontalSwitchToastLayout,
    InputBox,
    LeftColumnAlignment,
    LeftNavigationControlsSide,
    LoadingStyle,
    NavigationBarPosition,
    NavigationControlsBar,
    NavigationControlsSide,
    NotificationPolicy,
    PulseLoading,
    SchemeName,
    Scrollbar,
    SessionBar,
    ShownUnreadCount,
    SwitchToastLayout,
    TabBarNavigationControls,
    TopNavigationBar,
    UnreadCount,
)
from toad.setting_declarations import (
    FamilyChoices,
    SettingsDeclaration,
)
from toad.sourced_state import WholeState
from toad.terminal_origin import TerminalLayout
from toad.version import CheckedVersionMonitor, VersionMonitor

from formbridge.forms.declared_fields import FieldPath, FormPage, Multiline
from toad.setting_declarations import AgentPart
from formbridge.forms.declared_fields import DeclaredField
from toad.setting_declarations import SectionPart

from formbridge.hint_keys import FullKeyHints, HintLabelStyle, NextLetterHints


class HintLabels(TitledChoice, DeclaredChoice, HintLabelStyle, affix="HintLabels"):
    """The native caption behavior is also the saved settings choice."""


class NextLetterHintLabels(NextLetterHints, HintLabels):
    title = "Next letter"


class FullKeyHintLabels(FullKeyHints, HintLabels):
    title = "Full key"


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

    queue_summary_lines: Annotated[
        int, FieldLabel("Max delivery preview lines"), Ge(1), Le(8),
        PromptSettingEffects.apply_delivery_preview, WireName("queue-summary-lines"),
    ] = 3
    """Maximum wrapped lines shown by the delivery preview strip above the prompt."""

    goal_bar_max_percent: Annotated[
        int, FieldLabel("Max goal bar height (%)"), Ge(10), Le(50),
        effects.conversation_layout, WireName("goal-bar-max-percent"),
    ] = 20
    """Maximum share of window height the peer goal bar may occupy (10–50%)."""

    completion_rows: Annotated[
        int, FieldLabel("Completion popup rows"), Ge(2), Le(16),
        PromptSettingEffects.apply_input_layout, WireName("completion-rows"),
    ] = 6
    """Maximum visible rows in the @mention and /command completion popup."""




@dataclass(frozen=True)
class SurfaceViewSettings(SettingsDeclaration, scopes=(AgentSettingsScope,)):
    rows: Annotated[
        int, FieldLabel("Visible rows"), Ge(1), SurfaceViewFollower.surface_preferences_changed,
    ] = 16
    """Maximum rows of a live display inside a message. Scroll over it to read the rest;
    at either edge, scrolling continues through the conversation. Each reader keeps its
    own position. This changes the view, never the running resource or retained history."""




@dataclass(frozen=True)
class ContextMenuSettings(SettingsDeclaration):
    hold_ms: Annotated[
        int,
        FieldLabel("Press-and-hold time (ms)"),
        Ge(100),
        Le(1500),
        effects.context_menu,
        WireName("hold-ms"),
    ] = 300
    """How long to hold a finger still before opening a right-click context menu (ms)."""

    separators: Annotated[
        bool,
        FieldLabel("Show row separators"),
        effects.context_menu,
    ] = True
    """Draw a slim 1px horizontal divider between context-menu options."""

    touch_row_height: Annotated[
        int,
        FieldLabel("Touch row height (px)"),
        Ge(24),
        Le(64),
        effects.context_menu,
        WireName("touch-row-height"),
    ] = 34
    """Minimum height of each context-menu option on touch screens (in device-independent pixels)."""

    row_padding: Annotated[
        int,
        FieldLabel("Option vertical padding (px)"),
        Ge(0),
        Le(12),
        effects.context_menu,
        WireName("row-padding"),
    ] = 1
    """Vertical padding above and below each context-menu option label."""


@dataclass(frozen=True)
class ListChromeSettings(SettingsDeclaration):
    row_separators: Annotated[
        bool,
        FieldLabel("Show list row separators"),
        effects.list_chrome,
        WireName("row-separators"),
    ] = True
    """Draw slim 1px horizontal dividers between rows in filter dialogs and sidebar lists/trees."""

    separator_opacity: Annotated[
        int,
        FieldLabel("Row separator opacity (%)"),
        Ge(0),
        Le(100),
        effects.list_chrome,
        WireName("separator-opacity"),
    ] = 35
    """Opacity of list/tree row dividers (0–100%)."""

    row_padding: Annotated[
        int,
        FieldLabel("List row vertical padding (px)"),
        Ge(0),
        Le(12),
        effects.list_chrome,
        WireName("row-padding"),
    ] = 4
    """Vertical padding above and below each row in filter lists and pickers."""

    selection_rail: Annotated[
        bool,
        FieldLabel("Show accent selection rail"),
        effects.list_chrome,
        WireName("selection-rail"),
    ] = True
    """Draw a 2px accent bar on the left edge of the selected row."""

    border_radius: Annotated[
        int,
        FieldLabel("Control corner radius (px)"),
        Ge(0),
        Le(12),
        effects.list_chrome,
        WireName("border-radius"),
    ] = 4
    """Corner radius of inputs, buttons, lists, tables, and dialog tabs (0–12 px)."""


@dataclass(frozen=True)
class OverlayChromeSettings(SettingsDeclaration):
    scrollbar_still_ms: Annotated[
        int,
        FieldLabel("Overlay scrollbar idle delay (ms)"),
        Ge(200),
        Le(5000),
        effects.overlays,
        WireName("scrollbar-still-ms"),
    ] = 1000
    """How long a scroll area stays still before its overlay scrollbar fades out."""

    scrollbar_thickness: Annotated[
        int,
        FieldLabel("Scrollbar thickness (px)"),
        Ge(4),
        Le(24),
        effects.overlays,
        WireName("scrollbar-thickness"),
    ] = 12
    """Width of vertical scrollbars and height of horizontal scrollbars at 100% zoom."""

    scrollbar_radius: Annotated[
        int,
        FieldLabel("Scrollbar handle corner radius (px)"),
        Ge(0),
        Le(12),
        effects.overlays,
        WireName("scrollbar-radius"),
    ] = 2
    """Corner radius of scrollbar thumbs across sidebar trees and overlay scrollbars."""

    scrollbar_min_thumb: Annotated[
        int,
        FieldLabel("Scrollbar minimum thumb size (px)"),
        Ge(12),
        Le(64),
        effects.overlays,
        WireName("scrollbar-min-thumb"),
    ] = 24
    """Minimum length of a scrollbar handle so long histories remain easy to grab."""

    max_notices: Annotated[
        int,
        FieldLabel("Max stacked notices"),
        Ge(1),
        Le(10),
        effects.overlays,
        WireName("max-notices"),
    ] = 3
    """Maximum floating notice cards shown at once; older notices give way to newer ones."""

    notice_border_opacity: Annotated[
        int,
        FieldLabel("Notice border opacity (%)"),
        Ge(0),
        Le(100),
        effects.overlays,
        WireName("notice-border-opacity"),
    ] = 45
    """Opacity of the outer border on floating notice and pending-work cards (0–100%)."""

    notice_radius: Annotated[
        int,
        FieldLabel("Notice corner radius (px)"),
        Ge(0),
        Le(16),
        effects.overlays,
        WireName("notice-radius"),
    ] = 4
    """Corner radius of floating notice and pending-work cards."""

    toast_radius: Annotated[
        int,
        FieldLabel("Tab-switch toast corner radius (px)"),
        Ge(0),
        Le(24),
        effects.overlays,
        WireName("toast-radius"),
    ] = 10
    """Corner radius of the floating tab-switch name overlay."""

    toast_padding_x: Annotated[
        int,
        FieldLabel("Tab-switch toast horizontal padding (px)"),
        Ge(4),
        Le(40),
        effects.overlays,
        WireName("toast-padding-x"),
    ] = 18
    """Horizontal padding inside the floating tab-switch name overlay."""

    toast_padding_y: Annotated[
        int,
        FieldLabel("Tab-switch toast vertical padding (px)"),
        Ge(2),
        Le(32),
        effects.overlays,
        WireName("toast-padding-y"),
    ] = 12
    """Vertical padding inside the floating tab-switch name overlay."""


@dataclass(frozen=True)
class SidebarChromeSettings(SettingsDeclaration):
    panel_header_padding: Annotated[
        int,
        FieldLabel("Panel header vertical padding (px)"),
        Ge(0),
        Le(16),
        effects.sidebar_chrome,
        WireName("panel-header-padding"),
    ] = 4
    """Vertical padding above and below each collapsible sidebar panel header."""

    search_padding_y: Annotated[
        int,
        FieldLabel("Search input vertical padding (px)"),
        Ge(0),
        Le(12),
        effects.sidebar_chrome,
        WireName("search-padding-y"),
    ] = 3
    """Vertical padding inside sidebar search inputs."""

    search_radius: Annotated[
        int,
        FieldLabel("Search input corner radius (px)"),
        Ge(0),
        Le(12),
        effects.sidebar_chrome,
        WireName("search-radius"),
    ] = 2
    """Corner radius of sidebar search inputs."""

    show_search_divider: Annotated[
        bool,
        FieldLabel("Show search bar divider"),
        effects.sidebar_chrome,
        WireName("show-search-divider"),
    ] = True
    """Draw a 1px divider below the sidebar search bar."""

    picker_padding_y: Annotated[
        int,
        FieldLabel("Panel picker vertical padding (px)"),
        Ge(0),
        Le(12),
        effects.sidebar_chrome,
        WireName("picker-padding-y"),
    ] = 4
    """Vertical padding inside the thread sidebar's panel picker combo box."""


@dataclass(frozen=True)
class TabBarSettings(SettingsDeclaration):
    max_title_chars: Annotated[
        int,
        FieldLabel("Max title characters per tab"),
        Ge(6),
        Le(40),
        effects.tab_bar,
        WireName("max-title-chars"),
    ] = 16
    """Maximum character width before a tab title scrolls as a marquee."""

    min_visible_tabs: Annotated[
        int,
        FieldLabel("Minimum visible tabs across strip"),
        Ge(1),
        Le(8),
        effects.tab_bar,
        WireName("min-visible-tabs"),
    ] = 3
    """Upper bound on a single tab's width as a fraction of the visible tab strip (1/N)."""

    tab_gap: Annotated[
        int,
        FieldLabel("Gap between tabs (px)"),
        Ge(0),
        Le(12),
        effects.tab_bar,
        WireName("tab-gap"),
    ] = 3
    """Horizontal spacing between adjacent workspace tabs."""

    tab_pad_left: Annotated[
        int,
        FieldLabel("Tab left padding (px)"),
        Ge(1),
        Le(16),
        effects.tab_bar,
        WireName("tab-pad-left"),
    ] = 5
    """Left horizontal padding inside each workspace tab."""


@dataclass(frozen=True)
class UiSettings(SettingsDeclaration):
    column: Annotated[bool, FieldLabel("Enable column?"), effects.conversation_layout] = False
    column_width: Annotated[
        int, FieldLabel("Width of the column"), Ge(40), effects.conversation_layout,
        WireName("column-width"),
    ] = 100
    column_alignment: Annotated[
        type[ColumnAlignment], FieldLabel("Column alignment"),
        FamilyChoices(ColumnAlignment), effects.conversation_layout,
        WireName("column-alignment"),
    ] = LeftColumnAlignment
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
    surfaces: Annotated[SurfaceViewSettings, FieldLabel("Live displays")] = field(
        default_factory=SurfaceViewSettings
    )
    history_buffer_viewports: Annotated[
        int,
        FieldLabel("History buffer in message-area heights"),
        Ge(1),
        effects.history_buffer_viewports,
        WireName("history-buffer-viewports"),
    ] = PresentationBudget().buffer_viewports
    input: Annotated[InputSettings, FieldLabel("Input box")] = field(
        default_factory=InputSettings
    )
    message_style: Annotated[
        type[WireMessageStyle], FieldLabel("Bus message layout"), FamilyChoices(WireMessageStyle),
        effects.message_style, WireName("message-style"),
    ] = IrcMessageStyle
    info_bar: Annotated[bool, FieldLabel("Enable info bar?"), effects.visibility, WireName("info-bar"),] = True
    status_line: Annotated[
        bool, FieldLabel("Show status line in the info bar?"), effects.visibility,
        WireName("status-line"),
    ] = True
    agent_title: Annotated[
        bool, FieldLabel("Show agent title the info bar?"), effects.visibility,
        WireName("agent-title"),
    ] = True
    throbber: Annotated[
        type[LoadingStyle], FieldLabel("Thinking animation"), FamilyChoices(LoadingStyle)
    ] = PulseLoading
    prune_low_mark: Annotated[int, FieldLabel("Target lines"), Ge(100)] = 1500
    prune_excess: Annotated[int, FieldLabel("Additional lines"), Ge(0)] = 1000
    navigation_bar: Annotated[
        type[NavigationBarPosition], FieldLabel("Navigation bar"),
        FamilyChoices(NavigationBarPosition), effects.conversation_layout,
        WireName("navigation-bar"),
    ] = TopNavigationBar
    navigation_controls_bar: Annotated[
        type[NavigationControlsBar], FieldLabel("Menu and arrows on"),
        FamilyChoices(NavigationControlsBar), effects.conversation_layout,
        WireName("navigation-controls-bar"),
    ] = TabBarNavigationControls
    navigation_controls_side: Annotated[
        type[NavigationControlsSide], FieldLabel("Menu and arrows side"),
        FamilyChoices(NavigationControlsSide), effects.conversation_layout,
        WireName("navigation-controls-side"),
    ] = LeftNavigationControlsSide
    wheel_scroll_rows: Annotated[
        int, FieldLabel("Rows per mouse wheel notch"), Ge(1), effects.wheel_scroll_rows,
        WireName("wheel-scroll-rows"),
    ] = 1
    """Vertical rows per wheel event in transcripts and sidebars. Increase for faster travel."""

    context_menu: Annotated[
        ContextMenuSettings, FieldLabel("Context menu"), WireName("context-menu"),
    ] = field(default_factory=ContextMenuSettings)
    """Press-and-hold timing and visual density of right-click / pop-up menus."""

    list_chrome: Annotated[
        ListChromeSettings, FieldLabel("Lists & dialogs"), WireName("list-chrome"),
    ] = field(default_factory=ListChromeSettings)
    """Row separators, vertical density, and selection rail for Qt filter dialogs and sidebar lists."""

    overlays: Annotated[
        OverlayChromeSettings, FieldLabel("Overlays & notices"), WireName("overlays"),
    ] = field(default_factory=OverlayChromeSettings)
    """Overlay scrollbar fade timing, floating notice cards, and tab-switch toast appearance."""

    sidebar_chrome: Annotated[
        SidebarChromeSettings, FieldLabel("Sidebar layout"), WireName("sidebar-chrome"),
    ] = field(default_factory=SidebarChromeSettings)
    """Spacing, corner radius, and dividers for sidebar search bars, headers, and panel pickers."""

    tab_bar: Annotated[
        TabBarSettings, FieldLabel("Tab bar"), WireName("tab-bar"),
    ] = field(default_factory=TabBarSettings)
    """Tab width cap, visible tab floor, gap, and padding for the workspace tab strip."""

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

    """Row bounds for the live displays carried by messages."""

    """Prepare and retain this distance on both sides of the reader. Memory and widget limits still apply."""

    """The prompt you type messages and shell commands into."""

    """How a conversation tab first lays out bus messages; its toggle switches the open tab."""

    """The info bar is the text below the prompt text area. Disable for more space."""

    """The status line shows tokens and cost (not available in all agents)."""

    """Disable for a little extras space."""

    """Animation to show while waiting for the agent to respond"""

    """Keep at least this many number of lines of conversation (minimum 100)."""

    """Start removing lines when the conversation has this number of lines more than the target (see 'Target lines')."""

    """Enable for a fixed column size. Disable to use the full screen width."""

    """Width of the column if enabled. Minimum 40 characters."""

    """Place the conversation column on the left, in the center, or on the right."""

    """Scale of message text in graphical views, from 50% to 200%."""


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
class ChannelListSettings(SettingsDeclaration, scopes=(ProjectSettingsScope, ChannelViewSettingsScope)):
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
class AgentSettings(SettingsDeclaration, scopes=(AgentSettingsScope,)):
    thoughts: Annotated[bool, FieldLabel("Agent thoughts"), effects.visibility] = True
    """Show agent's 'thoughts' in the conversation?"""


    @classmethod
    def section_parts(cls, field: DeclaredField) -> tuple[SectionPart, ...]:
        return (*super().section_parts(field), AgentPart())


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


SETTINGS = FieldPath(ToadSettings)
"""Names a setting: `SETTINGS.sidebar.hide`."""


class GlobalSettingsState(WholeState):
    """The global settings: what every project, channel and thread follows until it holds its
    own value. It is the top of the scope chain the Settings panel draws."""

    def source_text(self, path: str) -> str:
        return "Global setting"

    def is_field_marked(self, path: str, changed: bool) -> bool:
        """At Global scope, mark only fields changed since the last save."""
        return changed
