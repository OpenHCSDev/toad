from __future__ import annotations

import asyncio
import shlex
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, replace
from pathlib import Path
from types import FunctionType
from agent_comms.projects.checkouts import Checkout
from typing import ClassVar, Iterable, Self, Sequence


from metaclass_registry.declared_family import DeclaredFamily
from pygments.token import Token
from rich.text import Text, Text as RichText
from textual import containers, events, getters, on, widgets, work
from textual._activation import PrimaryActivation
from textual.highlight import HighlightTheme, TokenType, highlight
from textual.layout import ArrangeResult, WidgetPlacement
from textual.layouts.horizontal import HorizontalLayout
from textual.message import Message
from textual.view import (
    AUTO,
    FocusWithinView,
    WidgetView,
)
from toad.client.project_paths import ProjectPathSearch
from toad.native_style import (
    AutoLineLabel,
    AutoWidth,
    HiddenSidePadded,
    InlineRowAction,
    RightPaddedAuto,
    SidePadding,
)
from toad.key_modes import ModalKeyMode
from toad.screens.modal import CenteredDismissibleScreen, ModalFrame
from toad.settings_scope import SettingsReader
from toad.slash_command_results import SlashCommandResults
from toad.visuals.columns import Columns
from toad.widget_actions import Activates
from toad.widget_contracts import TakesInputContract
from textual.actions import SkipAction
from textual.app import ComposeResult
from textual.widget import Widget
from textual.widgets.text_area import EditingMode
from toad.neovim_editing import NeovimEditorSurface, NeovimUpdated
from textual.document._editing import EditingFailure
from textual.content import Content, Span
from textual.css.native import DeclaresTheme, NativeDeclaration, Percent, TextVariable, Variable
from textual.css.scalar import Scalar
from textual.css.styles import Styles
from textual.color import TRANSPARENT
from textual.css._style_properties import Edges
from textual.geometry import Offset, Region, Spacing
from textual.reactive import Initialize, Required, var
from textual.widgets import DirectoryTree, Input, Label, OptionList, TextArea
from textual.widgets.option_list import Option
from textual.widgets.text_area import Selection, TextAreaComponent, TextAreaState
from toad.widgets.prompt_controls import (
    AttachedFiles,
    DeliveryControls,
    EditingModeLabel,
    InfoBar,
    ModeSwitcher,
    StatusLine,
)
from ui_theme.scheme import ErrorColour, MutedColour, PrimaryColour, SecondaryColour

from toad import danger, messages
from toad.clipboard_image import PastesClipboard, read_clipboard, save_clipboard_png
from toad.agent_binding import NoAgentConnection
from toad.core_event_carrier import CoreEventToadNode
from toad.client.composer_pool import ComposerDraft, ComposerPoolHost, DraftEditorState
from toad.client.input_decision import InputDecision, InputAccepted, RefusalFeedback
from toad.client.line_blocks import Span as LineSpan
from toad.client.message_files import MessagePromptComposer
from toad.client.prompt_composer import ComposerPrimaryView, InputBox, PromptComposer
from toad.native_style import (
    DismissibleVerticalGroup,
    Borderless,
    FillWidth,
    MutedAutoHeight,
    NoMargin,
    PrimaryActivationLabel,
    RightMargin,
    SecondaryMarginLabel,
    SingleLineRow,
    StartsHidden,
    TransparentBackground,
)
from toad.tone_paint import TonePaint
from toad.path_complete import AnyPath, CompletingEditor, DirectoriesOnly, FilesOnly, PathComplete
from toad.prompt_actions import (
    AttachFileAction,
    MessageAction,
    PromptAction,
    SubmitAction,
    SubmitInputAction,
    SubmitNowAction,
)
from toad.core.input_events import HistoryMove
from toad.cursor_movement import CursorMovement
from toad.client.prompt_composer import PromptSettingEffects
from toad.setting_widget import SettingVisibility
from toad.slash_command import SlashCommand
from toad.widget_actions import (
    Action,
    HiddenActions,
    LocalMethodKeys,
    NativeMethodKeys,
)
from toad.widgets.inline_message import span_content
from toad.widgets.model_switcher import ModelSwitcher
from toad.widgets.path_search import PathSearch
from toad.widgets.prompt_popup import (
    CompletionInput,
    CompletionOptionList,
    CompletionPopup,
    PromptHost,
    PromptPopup,
    SubmitCompletionPopup,
)
from toad.answer import Ask
from toad.widgets.interactive_dialog import PromptDialog
from toad.widgets.question import PromptQuestion, Question
from toad.widgets.selection import ChangingText, PointerSecondaryLabel
from textual.events import Resize
from textual.geometry import Size
from toad.client.condensed_path import condense_path
from toad.client.condensed_path import home_relative
import os.path


class SlashCompleteInput(CompletionInput):
    BINDING_GROUP_TITLE = "Fuzzy search slash commands"
    HELP = """\
## Slash command fuzzy search

Search for slash commands by typing a few characters from the command.

- **cursor keys** Navigate list
- **enter** Add command to prompt
- **escape** Dismiss fuzzy search
"""


class SlashComplete(SubmitCompletionPopup):
    """A widget to auto-complete slash commands."""

    input = getters.query_one(widgets.Input)
    option_list = getters.query_one(widgets.OptionList)

    slash_commands: var[list[SlashCommand]] = var(list)

    @dataclass
    class Completed(Message):
        command: str

    def __init__(
        self,
        slash_commands: Iterable[SlashCommand] | None = None,
    ) -> None:
        super().__init__()
        self.slash_commands = list(slash_commands) if slash_commands else []


        self.results = SlashCommandResults(case_sensitive=False)

    @classmethod
    def for_prompt(cls, prompt: PromptHost) -> Self | None:
        return cls().data_bind(slash_commands=type(prompt).slash_commands)

    def cursor_changed(self, movement) -> None:
        if movement.entered_slash:
            if self.prompt.prompt_text_area.document.get_line(0).startswith("/"):
                self.focus()

    @on(Completed)
    def insert_command(self, event: Completed) -> None:
        event.stop()
        area = self.prompt.prompt_text_area
        area.clear()
        area.insert(f"{event.command} ")
        self.dismiss_control()

    def compose_content(self) -> ComposeResult:
        yield SlashCompleteInput(compact=True, placeholder="fuzzy search")
        yield CompletionOptionList()

    def focus_content(self, scroll_visible: bool) -> None:
        self.refresh_commands()
        self.filter_slash_commands("")
        self.input.focus(scroll_visible)

    def refresh_commands(self) -> None:
        """Only an open completion view borrows current applicability."""
        if self.is_open:
            self.prompt.conversation.update_slash_commands()

    @on(widgets.Input.Changed)
    def on_input_changed(self, event: widgets.Input.Changed) -> None:
        event.stop()
        self.filter_slash_commands(event.value)

    async def watch_slash_commands(self, slash_commands: list[SlashCommand]) -> None:
        # Opening filters the current commands; a closed popup has no list.
        if self.is_open:
            self.filter_slash_commands(self.input.value)

    def filter_slash_commands(self, prompt: str) -> None:
        """Filter slash commands by the given prompt.

        Args:
            prompt: Text prompt.
        """
        if not self.is_open:
            return
        self.option_list.set_options(self.options(prompt))
        if self.display:
            self.option_list.highlighted = 0
        else:
            with self.option_list.prevent(widgets.OptionList.OptionHighlighted):
                self.option_list.highlighted = 0

    def options(self, text: str) -> list[Option]:
        """The ranked commands as rows: the name, its matched letters underlined, and its help."""
        colours, columns = self.app.colours, Columns("auto", "flex")
        rows = []
        for match in self.results.ranked(text, self.slash_commands):
            command = match.command
            name = span_content((command.name_span,), colours).add_spans(
                Span(index + 1, index + 2, "underline not dim") for index in match.offsets
            )
            rows.append(Option(columns.add_row(name, span_content((command.help_span,), colours)), id=command.command))
        return rows

    def submit(self) -> None:
        option_list = self.option_list
        if (option := option_list.highlighted_option) is not None:
            with self.input.prevent(widgets.Input.Changed):
                self.input.clear()
            self.post_message(self.Completed(option.id or ""))


class CommandText(DeclaredFamily, affix="Text"):
    """One decode joins actual text to its existing command declaration."""

    requires_agent = True

    def __init__(self, text: str):
        self.text = text

    @classmethod
    def decode_input(cls, text: str, commands: list[SlashCommand]) -> CommandText:
        name, separator, _arguments = text.partition(" ")
        command = next((item for item in commands if item.command == name), None)
        return DeclaredCommandText(text, command, bool(separator)) if command is not None else PlainCommandText(text)

    def highlight(self) -> tuple[LineSpan, ...]:
        return (LineSpan(self.text),)

    def retreat(self, editor, movement: CursorMovement) -> None:
        pass


class PlainCommandText(CommandText):
    pass


class DeclaredCommandText(CommandText):
    def __init__(self, text: str, command: SlashCommand, arguments_started: bool):
        super().__init__(text)
        self.command = command
        self.arguments_started = arguments_started

    @property
    def requires_agent(self):
        return self.command.requires_agent

    def highlight(self) -> tuple[LineSpan, ...]:
        return self.command.highlight_input(self.text, self.arguments_started)

    def retreat(self, editor, movement):
        if self.text == self.command.command and movement.retreating_first_line:
            editor.selection = Selection((0, 0), (0, len(self.text)))


class HistoryCursor(DeclaredFamily, affix="Cursor"):
    direction: int
    native_action: ClassVar[FunctionType]

    @classmethod
    @abstractmethod
    def at_edge(cls, editor) -> bool: ...

    @classmethod
    def try_move(cls, editor, select: bool, mode: EditingMode) -> bool:
        if (mode.allows_history_navigation and editor.selection.is_empty
                and not select):
            if cls.at_edge(editor):
                editor.publish_core(HistoryMove.for_mode(cls.direction, editor.shell_mode, editor.text))
                return True
        return False

    @classmethod
    def move(cls, editor, select: bool) -> None:
        if not cls.try_move(editor, select, editor.editing_mode):
            cls.native_action(editor, select)

    @classmethod
    def try_input(cls, editor, action: FunctionType) -> bool:
        return any(cursor.try_move(editor, False, editor.editing_mode)
                   for cursor in cls.members_with(cls) if cursor.native_action is action)


class PreviousHistoryCursor(HistoryCursor):
    direction = -1
    native_action = TextArea.action_cursor_up

    @classmethod
    def at_edge(cls, editor):
        return editor.navigator.is_first_wrapped_line(editor.cursor_location)


class NextHistoryCursor(HistoryCursor):
    direction = 1
    native_action = TextArea.action_cursor_down

    @classmethod
    def at_edge(cls, editor):
        return editor.navigator.is_last_wrapped_line(editor.cursor_location)
from textual.reactive import reactive

from formbridge.key_declarations import TextEntryMode
from weakref import ref


RE_MATCH_FILE_PROMPT = re.compile(r"(@\S+)|@\"(.*)\"")


class TextualHighlightTheme(HighlightTheme):
    """Contains the style definition for user with the highlight method."""

    STYLES: dict[TokenType, str] = {
        Token.Comment: "$text 60%",
        Token.Error: "$text-error on $error-muted",
        Token.Generic.Strong: "bold",
        Token.Generic.Emph: "italic",
        Token.Generic.Error: "$text-error on $error-muted",
        Token.Generic.Heading: "$text-primary underline",
        Token.Generic.Subheading: "$text-primary",
        Token.Keyword: "$text-accent",
        Token.Keyword.Constant: "bold $text-success 80%",
        Token.Keyword.Namespace: "$text-error",
        Token.Keyword.Type: "bold",
        Token.Literal.Number: "$text-warning",
        Token.Literal.String.Backtick: "$text 60%",
        Token.Literal.String: "$text-success 90%",
        Token.Literal.String.Doc: "$text-success 80% italic",
        Token.Literal.String.Double: "$text-success 90%",
        Token.Name: "$text-primary",
        Token.Name.Attribute: "$text-warning",
        Token.Name.Builtin: "$text-accent",
        Token.Name.Builtin.Pseudo: "italic",
        Token.Name.Class: "$text-warning bold",
        Token.Name.Constant: "$text-error",
        Token.Name.Decorator: "$text-primary bold",
        Token.Name.Entity: "$text",
        Token.Name.Function: "$text-warning underline",
        Token.Name.Function.Magic: "$text-warning underline",
        Token.Name.Tag: "$text-primary bold",
        Token.Name.Variable: "$text-secondary",
        Token.Number: "$text-warning",
        Token.Operator: "bold",
        Token.Operator.Word: "bold $text-error",
        Token.String: "$text-success",
        Token.Whitespace: "",
    }


class HighlightLanguage(ABC):
    """Syntax-highlighting mode for `HighlightedTextArea`."""

    @classmethod
    @abstractmethod
    def highlight_lines(cls, area: HighlightedTextArea, text: str) -> list[Content]: ...


class MarkdownHighlight(HighlightLanguage):
    """Highlight prompt text as Markdown with `@file` references."""

    @classmethod
    def highlight_lines(cls, area: HighlightedTextArea, text: str) -> list[Content]:
        return area.highlight_markdown(text).split("\n", allow_blank=True)[:-1]


class ShellHighlight(HighlightLanguage):
    """Highlight prompt text as a shell command."""

    @classmethod
    def highlight_lines(cls, area: HighlightedTextArea, text: str) -> list[Content]:
        return area.highlight_shell(text).split("\n", allow_blank=True)


class HighlightedTextArea(TextArea):
    highlight_language: reactive[type[HighlightLanguage]] = reactive(lambda: MarkdownHighlight)

    def __init__(
        self,
        text: str = "",
        *,
        disabled: bool = False,
        placeholder: str | Content = "",
    ):
        self._text_cache: dict[int, Text] = {}
        self._highlight_lines: list[Content] | None = None
        super().__init__(
            text,
            disabled=disabled,
            highlight_cursor_line=False,
            placeholder=placeholder,
        )
        self.compact = True

    def _clear_caches(self) -> None:
        self._highlight_lines = None
        self._text_cache.clear()

    def watch_highlight_language(self) -> None:
        self._clear_caches()

    def notify_style_update(self) -> None:
        # Highlighted content resolves its styles when rendered: only the
        # rendered lines depend on CSS, not the (costly) highlighting.
        self._text_cache.clear()
        return super().notify_style_update()

    @property
    def highlight_lines(self) -> Sequence[Content]:
        if self._highlight_lines is None:
            text = self.text
            if text.startswith("/") and "\n" not in text:
                content = self.highlight_slash_command(text)
                self._highlight_lines = [content]
                return self._highlight_lines

            self._highlight_lines = self.highlight_language.highlight_lines(self, text)
        return self._highlight_lines

    def highlight_slash_command(self, text: str) -> Content:
        return Content.styled(text, "$text-success")

    def highlight_markdown(self, text: str) -> Content:
        """Highlight markdown content.

        Args:
            text: Text containing Markdown.

        Returns:
            Highlighted content.
        """
        content = highlight(
            text + "\n```",
            language="markdown",
            theme=TextualHighlightTheme,
        )
        content = content.highlight_regex(RE_MATCH_FILE_PROMPT, style="$primary")
        return content

    def highlight_shell(self, text: str) -> Content:
        """Highlight text with a bash shell command.

        Args:
            text: Text containing shell command.

        Returns:
            Highlighted content.
        """
        content = highlight(text, language="sh")
        return content

    def _build_highlight_map(self) -> None:
        # TextArea rebuilds its derived rows here, in the same call as every load, edit,
        # undo and redo. A Changed message arrives after a paint may already have
        # cached the previous text's line under a key that never changes again.
        self._clear_caches()
        super()._build_highlight_map()

    def invalidate_engine_regions(self, regions) -> None:
        # Engine edits to an editor without a syntax query skip the rebuild above.
        self._clear_caches()
        super().invalidate_engine_regions(regions)

    def get_line(self, line_index: int) -> Text:
        if (cached_line := self._text_cache.get(line_index)) is not None:
            return cached_line.copy()
        try:
            line = self.highlight_lines[line_index]
        except IndexError:
            return Text("", end="", no_wrap=True)
        rendered_line = list(line.render_segments(self.visual_style))
        text = Text.assemble(
            *[(text, style) for text, style, _ in rendered_line],
            end="",
            no_wrap=True,
        )
        self._text_cache[line_index] = text.copy()
        return text


class PaddedRowActionLabel(InlineRowAction, SidePadding, Label):
    """Inline row action label with horizontal padding."""


class PrimaryInputButton(ComposerPrimaryView, PaddedRowActionLabel):
    """A native trigger for the existing shared Send/Stop action."""

    def show_primary(self, glyph: str, title: str) -> None:
        self.update(glyph)
        self.tooltip = title

    def __init__(self, composer: PromptComposer) -> None:
        self.composer = composer
        super().__init__("", markup=False)

    def sync_action(self) -> None:
        self.composer.primary_action.present(self)

    def activate(self) -> None:
        self.composer.primary_action.trigger(self.composer)


class AttachInputButton(PaddedRowActionLabel):
    """Open the message composer's existing file picker."""

    def __init__(self, composer: MessagePromptComposer) -> None:
        self.composer = composer
        super().__init__(AttachFileAction.glyph, markup=False)
        self.tooltip = AttachFileAction.title

    def sync_availability(self) -> None:
        self.display = self.composer.takes_files

    def activate(self) -> None:
        self.composer.attach_file()


class InputControls(AutoWidth, containers.HorizontalGroup):
    """The mode badge and available input buttons move as one native group."""


class ComposerInputLayout(HorizontalLayout):
    """Native text/control measurements around InputBox's shared placement rule."""

    def __init__(self, box: InputBox, label: Widget, editor: TextArea, controls: Widget) -> None:
        super().__init__()
        self.box = box
        self.label = label
        self.editor = editor
        self.controls = controls

    def last_line_width(self) -> int:
        return self.editor.wrapped_document.location_to_offset(self.editor.document.end).x

    def arrange(self, parent: Widget, children: list[Widget], size: Size, greedy: bool = True) -> ArrangeResult:
        del children
        placements = super().arrange(parent, [self.label, self.editor], size, greedy)
        editor = placements[1].region
        viewport = parent.layout_viewport
        width = self.controls.get_content_width(size, viewport)
        height = self.controls.get_content_height(size, viewport, width)
        tail = self.box.trailing_controls(
            editor.width,
            width,
            self.last_line_width,
            self.editor.wrapped_document.height,
            max(1, editor.height),
            1,
        )
        placements.append(WidgetPlacement(
            Region(editor.x + tail.left, editor.y + tail.row, width, height),
            Offset(0, 0),
            Spacing(0, 0, 0, 0),
            self.controls,
        ))
        return placements


class TextPrompt(containers.HorizontalGroup):
    """The full-width editor and trailing controls; hidden while asking a question."""

    @property
    def layout(self) -> ComposerInputLayout:
        return self._composer_layout

    def __init__(self, box: InputBox, label: Widget, editor: TextArea, controls: Widget) -> None:
        self._composer_layout = ComposerInputLayout(box, label, editor, controls)
        super().__init__(label, editor, controls)


class FilePickerScreen(CenteredDismissibleScreen[None]):
    """A picker over the files of one composer's machine, starting at its project."""

    heading: str

    def __init__(self, composer: MessagePromptComposer, root: Path) -> None:
        super().__init__()
        self.composer, self.root = composer, root

    def compose(self) -> ComposeResult:
        with ModalFrame():
            yield Label(self.heading)
            yield from self.compose_picker()

    @abstractmethod
    def compose_picker(self) -> ComposeResult:
        """The picker's own controls, under its title."""

    async def attach(self, path: Path) -> None:
        """The chosen file goes to the composer; the picker closes first."""
        self.dismiss()
        await self.composer.attach_path(path)


class FileBrowserAction(Action, affix="Action"):
    """Keys the file browser answers."""


class ParentFolderAction(FileBrowserAction):
    """Browse the folder above the one shown."""

    keys = {TextEntryMode: ("backspace",)}
    show = True

    def apply(self, tree: FileBrowserTree) -> None:
        tree.path = Path(tree.path).parent


class FileBrowserTree(NativeMethodKeys, DirectoryTree, actions=(FileBrowserAction,)):
    """Every file and folder, not only what git keeps: a file to attach can be anywhere."""


class FileBrowserScreen(FilePickerScreen):
    heading = "Attach a file · enter opens or attaches · backspace goes up · escape closes"

    def compose_picker(self) -> ComposeResult:
        yield FileBrowserTree(self.root)

    @on(DirectoryTree.FileSelected)
    async def file_selected(self, event: DirectoryTree.FileSelected) -> None:
        event.stop()
        await self.attach(event.path)


class PathSearchScreen(ProjectPathSearch, FilePickerScreen):
    heading = "Attach a project file · type to search · enter attaches · escape closes"

    def __init__(self, composer: MessagePromptComposer, root: Path) -> None:
        super().__init__(composer, root)
        self.start_path_search(root)
        self.spellings: list[str] = []

    def compose_picker(self) -> ComposeResult:
        yield Input(compact=True, placeholder="fuzzy search")
        yield OptionList()

    @on(events.Mount)
    async def list_project(self) -> None:
        self.query_one(Input).focus()
        self.spellings = self.spell_paths(await self.scan_paths(add_directories=False))
        await self.rank_paths(self.spellings)
        self.show_paths(self.spellings)

    def show_paths(self, paths: list[str]) -> None:
        options = self.query_one(OptionList)
        options.set_options([Option(path, id=path) for path in paths[:100]])
        options.highlighted = 0

    async def search(self, text: str) -> None:
        self.show_paths(await self.ranked(text) if text else self.spellings)

    @on(Input.Changed)
    async def _query_changed(self, event: Input.Changed) -> None:
        await self.search(event.value)

    @on(Input.Submitted)
    def submit(self, event: Input.Submitted) -> None:
        """Enter in the search attaches the highlighted path, as choosing it does."""
        self.query_one(OptionList).action_select_cursor()

    @on(OptionList.OptionSelected)
    async def option_selected(self, event: OptionList.OptionSelected) -> None:
        await self.attach(self.root / event.option.id)


class AgentInfo(SettingVisibility, PrimaryActivationLabel, setting="ui.agent_title"):
    width = AUTO
    # Any agent state, connected or not, leaves the status line its room.
    max_width = Scalar.parse("60%")
    margin = Spacing(0, 1, 0, 0)

    @property
    def padding(self):
        return Spacing(*self.settings.ui.input.box.agent_info_padding)

    @property
    def primary_activation(self):
        return self.query_ancestor(Prompt).on_agent_info_click

class ModeInfo(
    PrimaryActivation,
    HiddenSidePadded,
    NoMargin,
    PointerSecondaryLabel,
):
    """Shown while the agent has a current mode; hover underlines it."""

    native_theme = (NativeDeclaration.of(Styles.background, Variable(SecondaryColour.name), Percent(10)),)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.dock = "right"

    @property
    def primary_activation(self):
        return self.query_ancestor(Prompt).on_mode_info_click


class OpensQueue(StartsHidden, Activates):
    """A prompt control whose activation opens the conversation's queue menu."""

    def activate(self) -> None:
        self.query_ancestor(Prompt).conversation.open_queue_menu()


class QueueSummary(OpensQueue, ChangingText, MutedAutoHeight, TonePaint, Label, can_focus=True):
    """Shows queued messages and opens their delivery status when selected."""
    tone = PromptComposer.queue_tone


    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.max_height = PromptComposer.queue_summary_lines


class QueueHint(OpensQueue, AutoLineLabel, SecondaryMarginLabel, can_focus=True):
    """The held count in the info bar while the delivery preview is off; selecting it
    opens the queue, as the summary does."""


class DirectoryBounds(DeclaresTheme):
    """Where the shown directory lies relative to the project; each member owns its ink."""

    native_theme: ClassVar[tuple[NativeDeclaration, ...]] = (
        NativeDeclaration.of(Styles.color, TextVariable(SecondaryColour.name)),
    )

    @classmethod
    def entered(cls, prompt: Prompt) -> None:
        """Staying inside the project needs no notice."""


class InsideProject(DirectoryBounds):
    pass


class OutsideProject(DirectoryBounds):
    native_theme = (NativeDeclaration.of(Styles.color, TextVariable(ErrorColour.name)),)

    @classmethod
    def entered(cls, prompt: Prompt) -> None:
        prompt.post_message(
            messages.Flash(
                "You have navigated away from the project directory",
                style="error",
                duration=5,
            )
        )


class PromptPath(RightMargin, FillWidth, SingleLineRow):
    """The info bar's directory, inked by where it lies relative to the project."""

    def native_declarations(self) -> tuple[NativeDeclaration, ...]:
        """The ink of the prompt's own directory bounds; the prompt owns that state."""
        return (*super().native_declarations(), *self.query_ancestor(Prompt).directory_bounds.declared_theme())


    path = reactive("")

    display_path = reactive("")

    def __init__(
        self,
        path: str = "",
        *,
        directory: bool = False,
    ) -> None:
        super().__init__()
        self.set_reactive(PromptPath.path, path)
        self._directory = directory

    @on(Resize)
    def on_resize(self) -> None:
        self.watch_path(self.path)

    def watch_path(self, path: str) -> None:
        if not path or not self.size.width:
            return
        if not super().tooltip:
            self.tooltip = os.path.abspath(os.path.expanduser(path))
        self.display_path = home_relative(path, directory=self._directory)

    def render(self) -> Content:
        self.watch_path(self.path)
        return Content(condense_path(self.display_path, self.size.width))

    def get_content_width(self, container: Size, viewport: Size) -> int:
        if self.display_path:
            return Content(self.display_path).cell_length
        else:
            return container.width


class PromptLabel(SettingsReader, WidgetView, Label):
    width = AUTO

    @property
    def padding(self):
        return Spacing(*self.settings.ui.input.box.label_padding)

    def render(self):
        return self.query_ancestor(Prompt).label_glyph()


class PromptContainer(TonePaint, SettingsReader, FocusWithinView, containers.HorizontalGroup):
    # The field typed into: the composer's input tone, a tier off the prompt and its band.
    tone = PromptComposer.input_tone

    @property
    def margin(self):
        return Spacing(*self.settings.ui.input.box.frame_margin)

    @property
    def padding(self):
        return Spacing(*self.settings.ui.input.box.frame_padding)

    @property
    def border(self):
        style = self.settings.ui.input.box.border_style
        colour = self.app.colours.colour(PrimaryColour if self.has_focus_within else MutedColour)
        return Edges(*(((style, colour if style else TRANSPARENT),) * 4))

    @on(events.MouseDown)
    def on_mouse_down(self, event: events.MouseUp) -> None:
        self.query_ancestor(Prompt).focus()


class PromptSubmissionState:
    """A coalesced editor request owns its intent until its callback takes it."""

    def request(self, editor: PromptTextArea, action: SubmitInputAction) -> PromptSubmissionState:
        # Queue behind the widget's earlier input events, never a timer.
        if editor.call_later(editor.submit_pending):
            return PendingPromptSubmission(action, editor.editing_mode)
        return self

    async def submit(self, editor: PromptTextArea) -> None:
        pass


@dataclass(frozen=True)
class PendingPromptSubmission(PromptSubmissionState):
    action: SubmitInputAction
    mode: EditingMode

    def request(self, editor: PromptTextArea, action: SubmitInputAction) -> PromptSubmissionState:
        if self.mode is editor.editing_mode:
            action = self.action.coalesce(action)
        return PendingPromptSubmission(action, editor.editing_mode)

    async def submit(self, editor: PromptTextArea) -> None:
        await editor._submit(self.action, self.mode)




class PromptTextArea(
    RefusalFeedback,
    CompletingEditor,
    PastesClipboard,
    RightPaddedAuto,
    CoreEventToadNode,
    LocalMethodKeys,
    TransparentBackground,
    Borderless,
    HighlightedTextArea,
    NeovimEditorSurface,
    actions=(PromptAction,),
):
    def neovim_record_cursor_width(self) -> None:
        self.record_cursor_width()  # type: ignore[attr-defined]

    def neovim_project_edit(self, result) -> None:
        self.project_engine_edit(result)  # type: ignore[attr-defined]
    HELP = """\
## Prompt

Talk to your agent in natural language.
See on-screen instructions for details.

- Be simple
- Be direct
- Nothing fancy
"""

    BINDING_GROUP_TITLE = "Prompt"

    native_components = {
        TextAreaComponent.PLACEHOLDER: (NativeDeclaration.of(Styles.color, TextVariable(MutedColour.name)),),
    }

    auto_completes: var[list[Option]] = var(list)
    shell_mode = var(False, bindings=True)
    path_complete: var[PathComplete] = var(Initialize(lambda obj: PathComplete()))
    suggestions: var[list[str] | None] = var(None)
    suggestions_index: var[int] = var(0)

    project_path = var[Checkout](Required())
    working_directory = var("")

    slash_commands: var[list[SlashCommand]] = var([])

    def __init__(self, *, prompt: Prompt) -> None:
        self._editor = ref(self)
        self._submission: PromptSubmissionState = PromptSubmissionState()
        super().__init__()
        # The composer that built this editor owns its turns, popups and modes.
        self.prompt = prompt
        self.editing_mode_label = EditingModeLabel("", markup=False)
        self.set_reactive(TextArea.editing_mode, prompt.initial_editing_mode)
        self.set_reactive(PromptTextArea.project_path, prompt.project_path)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.max_height = f"{PromptComposer.maximum_editor_viewport_percent}vh"

    def refuse_input(self, message: str) -> None:
        self.app.bell()
        self.post_message(messages.Flash(message, "error"))

    @property
    def can_enter_shell(self) -> bool:
        return self.submission_allowed and not self.text and not self.shell_mode

    def watch_slash_commands(self, slash_commands: list[SlashCommand]) -> None:
        self._clear_caches()
        self.notify_style_update()
        self.refresh()

    def highlight_slash_command(self, text: str) -> Content:
        return span_content(CommandText.decode_input(text, self.slash_commands).highlight(), self.app.colours)

    def highlight_shell(self, text: str) -> Content:
        """Override shell highlighting with additional danger detection."""
        content = super().highlight_shell(text)

        if not self.app.settings.shell.warn_dangerous:
            return content


        styles = danger.DangerStyles("bold $error", "bold reverse $error")
        spans = tuple(
            Span(*atom.span, style)
            for atom in danger.analyze(
                str(self.project_path.path), self.working_directory, content.plain
            )
            if (style := atom.level.highlight(styles))
        )
        content = content.add_spans(spans)
        return content

    @on(events.Mount)
    def on_mount(self) -> None:
        self.highlight_cursor_line = False
        self.hide_suggestion_on_blur = False
        self.editing_mode.attach(self)
        self.apply_keyboard_profile()
        self.call_after_refresh(lambda: self.show_editing_mode(self.editing_mode))

    def show_editing_mode(self, mode: EditingMode) -> None:
        """The editor owns its label before either widget is mounted."""
        if self.is_mounted:
            self.editing_mode_label.present_editing_mode(mode, self.has_focus)

    def watch_has_focus(self, focus: bool) -> None:
        self.show_editing_mode(self.editing_mode)

    def apply_keyboard_profile(self) -> None:
        self.call_later(self._apply_keyboard_profile)

    async def _apply_keyboard_profile(self) -> None:
        mode = self.screen.key_mode
        if type(self.editing_mode) is not mode:
            await self.switch_editing_mode(mode())

    @on(NeovimUpdated)
    async def on_neovim_updated(self, event: NeovimUpdated) -> None:
        event.stop()
        event.owner.paint(self)
        # A requested profile can outlive a refused transfer while RPC is pending.
        # The existing completion update retries from the saved preference.
        await self._apply_keyboard_profile()

    @property
    def submission_allowed(self) -> bool:
        return (
            self.editing_mode.accepts_text
            and not self.prompt.active_popup
        )

    def leave_modal_editor(self) -> None:

        self.prompt.conversation.window.focus(scroll_visible=False)

    def move_native_cursor_to_end(self) -> None:
        self.move_cursor(self.document.end)

    def clear_suggestions(self) -> None:
        self.suggestions = None
        self.suggestion = ""

    def _paste_clipboard_text(self, text: str) -> None:
        # A fresh Paste event posted directly here would bubble to App and be
        # forwarded back to the focused TextArea, inserting it a second time.
        self.editing_mode.paste(self, text)

    @work(group='clipboard-paste', exclusive=True)
    async def paste_clipboard(self) -> None:
        if self.read_only:
            return
        try:
            content = await read_clipboard()
            if self.is_attached:
                await content.paste_into(self)
        except (OSError, ValueError, TimeoutError) as error:
            self.app.show_error(error, 'Paste failed')

    async def attach_png(self, data: bytes) -> None:
        if self.shell_mode:
            self.notify('Leave shell mode to attach an image to a message.', title='Image attachment', severity='warning')
            return
        if (reference := await self.prompt.png_pasted(data)):
            self._paste_clipboard_text(reference)
            self.notify(f'PNG attached ({len(data):,} bytes). Enter sends it with your prompt.', title='Image attachment')

    async def paste_clipboard_text(self) -> None:
        text = (await self.app.clipboard_transport.paste(self.app)).text
        if text:
            self._paste_clipboard_text(text)
        else:
            self.notify('No text or supported image in the clipboard', title='Paste')

    async def tab_complete(self) -> None:
        if not self.editing_mode.accepts_text or not self.shell_mode:
            return
        prompt = self.prompt
        if not self.cursor_at_end_of_text:
            return
        _cursor_row, cursor_column = prompt.prompt_text_area.selection.end
        pre_complete = self.text[:cursor_column]
        post_complete = self.text[cursor_column:]
        shlex_tokens = shlex.split(pre_complete)
        if not shlex_tokens:
            return
        command = shlex_tokens[0]
        shell = self.app.settings.shell
        kinds = (DirectoriesOnly() if command in shell.directory_commands.splitlines()
                 else FilesOnly() if command in shell.file_commands.splitlines() else AnyPath())
        working_directory = Path(prompt.working_directory)
        completion = await self.path_complete(working_directory, shlex_tokens[-1], kinds=kinds)
        completion.apply(self, working_directory, shlex_tokens, post_complete)

    def replace_text(self, text: str) -> None:
        self.clear()
        self.insert(text)
        self.clear_suggestions()

    def offer(self, options: list[str]) -> None:
        if not options:
            self.clear_suggestions()
        elif options != self.suggestions:
            self.suggestions = options
            self.suggestions_index = 0
            self.suggestion = options[0]
        else:
            self.suggestions_index = (self.suggestions_index + 1) % len(options)
            self.suggestion = options[self.suggestions_index]

    async def _submit(self, action: SubmitInputAction, mode: EditingMode) -> None:
        """A refused or superseded transfer consumes no text and retains no intent."""
        if mode is not self.editing_mode:
            return
        try:
            if not await mode.flush(self):
                return
        except EditingFailure:
            return  # The engine already reported its failure; never submit stale text.
        if mode is not self.editing_mode:
            return
        if not self.has_focus or not self.submission_allowed:
            return
        input_text = CommandText.decode_input(self.text, self.slash_commands)
        if input_text.requires_agent:
            decision = self.prompt.input_decision
            decision.announce(self)
            if not decision.allows:
                return
        if self.suggestion:
            if " " not in self.text:
                self.insert(self.suggestion + " ")
            else:
                prompt = self.prompt
                last_token = shlex.split(self.text + self.suggestion)[-1]
                last_token_path = Path(prompt.working_directory) / last_token
                if last_token_path.is_dir():
                    self.insert(self.suggestion)
                else:
                    self.insert(self.suggestion + " ")
                self.suggestion = ""
            return
        shell = self.shell_mode
        event = action.submission_event(self.text, shell, self.prompt.take_files())
        self.clear()
        self.query_ancestor(TakesInputContract).take_input(event)
        if shell:
            self.prompt.shell_mode = False

    def before_engine_input(self, action: FunctionType) -> bool:
        return HistoryCursor.try_input(self, action)

    def action_cursor_up(self, select: bool = False):
        PreviousHistoryCursor.move(self, select)

    def action_cursor_down(self, select: bool = False):
        NextHistoryCursor.move(self, select)

    def action_delete_left(self) -> None:
        if not self.editing_mode.accepts_text:
            return super().action_delete_left()
        selection = self.selection
        if selection.start == selection.end and self.selection.end == (0, 0):
            self.prompt.shell_mode = False
            return
        return super().action_delete_left()

    def action_cursor_line_end(self, select: bool = False) -> None:
        """Move the cursor to the end of the line."""
        if not self.editing_mode.accepts_text:
            return super().action_cursor_line_end(select)
        if not self._has_cursor:
            self.scroll_end()
            return
        location = self.get_cursor_line_end_location()
        if location == self.cursor_location:
            # If the cursor is already at the end, then we assume the user wants to
            # scroll the conversation to the end

            self.prompt.conversation.jump_to_latest()
        else:
            self.move_cursor(location, select=select)

    def watch_selection(
        self, previous_selection: Selection, selection: Selection
    ) -> None:
        if self.is_mounted:
            self.changed(previous_selection, selection)

    def changed(self, previous: Selection, current: Selection) -> None:

        editor = self._editor()
        if editor is None:
            return
        if previous != current:
            editor.clear_suggestions()
        if not editor.editing_mode.accepts_text:
            return
        movement = CursorMovement(previous, current)
        prompt = editor.prompt
        if prompt.supports_completion and movement.moved_cursor:
            CompletionPopup.cursor_changed_in(prompt, movement)
            if current.end[0] == 0:
                line = editor.document.get_line(0)
                CommandText.decode_input(line, editor.slash_commands).retreat(editor, movement)

    def schedule_submission(self, action: SubmitInputAction) -> None:
        self._submission = self._submission.request(self, action)

    async def submit_pending(self) -> None:
        request, self._submission = self._submission, PromptSubmissionState()
        await request.submit(self)


class MessageTextArea(PromptTextArea, actions=(MessageAction,)):
    @property
    def can_enter_shell(self) -> bool:
        return False


class PromptFrameAction(Action, affix="Action"):
    """Keys the prompt frame answers, whether or not its editor exists yet."""


class EnterInsertAction(PromptFrameAction):
    """Show the latest prompt, ready for text entry."""

    title = "Focus prompt"
    keys = {ModalKeyMode: ("i",)}

    def apply(self, prompt: Prompt) -> None:
        prompt.enter_insert()


@dataclass(frozen=True)
class TextAreaDraftState(DraftEditorState):
    """Captured Textual `TextAreaState` (document, history, selection, and live `EditingMode`
    such as an embedded `NeovimEditing` buffer) retained while a pooled `Prompt` serves
    another tab."""

    state: TextAreaState

    def restore_into(self, composer: Prompt, host: ComposerPoolHost, text: str) -> None:
        editor = composer.prompt_text_area
        state = self.state
        previous_mode = editor.editing_mode
        editor._languages = {language.name: language for language in state.languages}
        editor.set_reactive(TextArea.language, state.language)
        editor.history = state.history
        editor._highlight_query = state.highlight_query
        editor.set_document(state.document)
        editor.paint_selection(state.selection)
        editor.editing_mode = state.editing_mode
        if previous_mode is state.editing_mode:
            state.editing_mode.attach(editor)
            editor.show_editing_mode(state.editing_mode)
        editor.record_cursor_width()
        editor.call_after_refresh(
            editor.scroll_to,
            x=state.scroll_x,
            y=state.scroll_y,
            animate=False,
            immediate=True,
        )
        editor.post_message(editor.Changed(editor).set_sender(editor))
        editor.update_suggestion()

    def discard(self) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return
        asyncio.ensure_future(self.state.editing_mode.close())


class Prompt(NativeMethodKeys, HiddenActions, PromptSettingEffects, TonePaint,
             DismissibleVerticalGroup, PromptComposer, PromptHost, actions=(PromptFrameAction,)):
    """The Textual composer; `PromptComposer` owns its submissions, queue, glyph and draft
    decisions, shared with Qt's `Composer`."""
    # `TonePaint` comes first in the bases, so its `tone` would hide the composer's own.
    tone = PromptComposer.area_tone


    TEXT_AREA_CLASS = PromptTextArea

    prompt_container = getters.query_one(PromptContainer)
    prompt_text_area = getters.query_one(PromptTextArea)
    prompt_label = getters.query_one(PromptLabel)
    editing_mode_label = getters.query_one(EditingModeLabel)
    path_search = getters.query_one(PathSearch)
    slash_complete = getters.query_one(SlashComplete)
    question = getters.query_one(Question)
    interactive_dialog = getters.query_one(PromptDialog)
    mode_switcher = getters.query_one(ModeSwitcher)
    model_switcher = getters.query_one(ModelSwitcher)

    slash_commands: var[list[SlashCommand]] = var(list)
    shell_mode = var(False)
    project_path = var[Checkout](Required(), init=False)
    working_directory = var("")
    display_directory = var("")
    directory_bounds: var[type[DirectoryBounds]] = var(lambda: InsideProject, init=False)
    agent_info = var(Content(""))
    _ask: var[Ask | None] = var(None)
    agent_binding = var(NoAgentConnection)
    model_history_scope = var("")
    status: var[str | Content | RichText] = var("")

    def sync_input_controls(self) -> None:
        """Refresh mounted native controls from their existing shared owners."""
        for primary in self.query(PrimaryInputButton):
            primary.sync_action()
        for attachment in self.query(AttachInputButton):
            attachment.sync_availability()
        self.query_one(TextPrompt).refresh(layout=True)

    def compose_input_controls(self) -> ComposeResult:
        return ()

    def submit(self) -> None:
        """A frame button enters the existing coalesced editor submission path."""
        editor = self.prompt_text_area
        editor.focus()
        editor.schedule_submission(SubmitAction())

    def __init__(
        self,
        *,
        project: Checkout,
        disabled: bool = False,
        submissions=None,
    ):
        super().__init__(disabled=disabled)
        self.set_reactive(Prompt.project_path, project)
        self.ask_queue: list[Ask] = []
        self.initial_editing_mode: EditingMode = EditingMode()
        self.submissions = submissions
        self._bound_host: ComposerPoolHost | None = None

    # ---- RebindableComposer: freeze draft on detach and rebind to another tab ----

    def pool_alive(self) -> bool:
        return self.is_mounted and self.is_attached and not self.is_leaving and not self._closing

    def _clear_conversation_watches(self, previous_host: object) -> None:
        sources = self.__dict__.get("_reactive_watch_sources")
        if sources is None or previous_host not in sources:
            return
        watched_attrs = sources.pop(previous_host)
        watchers = previous_host.__dict__.get("__watchers")
        if not watchers:
            return
        for attr in watched_attrs:
            if attr in watchers:
                watchers[attr] = [(node, cb) for node, cb in watchers[attr] if node is not self]

    def _bind_conversation_reactives(self, host: ComposerPoolHost) -> None:
        if self._bound_host is not None:
            self._clear_conversation_watches(self._bound_host)
        self._bound_host = host
        for attr in ("project_path", "working_directory", "agent_info", "agent_binding",
                     "model_history_scope", "status"):
            def _make_setter(name: str):
                def _setter(value: object) -> None:
                    setattr(self, name, value)
                return _setter
            self.watch(host, attr, _make_setter(attr), init=True)

    def capture_composer_draft(self) -> ComposerDraft:
        if (popup := self.active_popup) is not None:
            popup.dismiss()
        editor = self.prompt_text_area
        return ComposerDraft(
            text=editor.text,
            read_only_reason=str(editor.tooltip or "") if editor.disabled else "",
            commands=tuple(self.slash_commands),
            shell_mode=self.shell_mode,
            editor_state=TextAreaDraftState(editor.capture_editor_state()),
        )

    def reset_editor_draft(self, host: ComposerPoolHost, text: str) -> None:
        """Initialize the pooled `PromptTextArea` for a tab with no prior captured state.

        Never calls `editor.load_text()` or `editor.move_cursor()` before replacing
        `editing_mode`, because the previous tab's captured `NeovimEditing` buffer is
        still owned by that tab's `ComposerDraft`."""
        editor = self.prompt_text_area
        editor.history.clear()
        editor._set_document(text, editor.language)
        editor.paint_selection(Selection.cursor((0, 0)))
        editor.editing_mode = host.screen.key_mode()
        editor.post_message(editor.Changed(editor).set_sender(editor))
        editor.update_suggestion()

    def hold(self, reason: str) -> None:
        """A read-only view holds compose and says why; an empty reason opens it."""
        area = self.prompt_text_area
        area.disabled = bool(reason)
        area.tooltip = reason or None
        if area.disabled or not self.is_attached:
            return
        if self.screen.focused is None:
            self.screen.set_focus(area)

    def rebind_toolkit_conversation(self, host: ComposerPoolHost, draft: ComposerDraft) -> None:
        self.submissions = host.submissions
        self._bind_conversation_reactives(host)
        self.slash_commands = list(draft.commands)
        self.shell_mode = draft.shell_mode
        draft.editor_state.restore_into(self, host, draft.text)
        self.sync_configuration()
        self.sync_session()

    @property
    def input_decision(self) -> InputDecision:
        return InputAccepted() if self.shell_mode else super().input_decision

    @property
    def text(self) -> str:
        return self.prompt_text_area.text

    @text.setter
    def text(self, text: str) -> None:
        editor = self.prompt_text_area
        editor.text = text
        editor.editing_mode.move_to_end(editor)

    @property
    def supports_completion(self) -> bool:
        """This composer owns whether its current input mode admits completion."""
        return not self.shell_mode and self.prompt_text_area.editing_mode.accepts_text

    @property
    def active_popup(self) -> PromptPopup | None:
        return next((popup for popup in self.query(PromptPopup) if popup.is_open), None)

    async def png_pasted(self, data: bytes) -> str:
        """What a pasted image leaves in the text. A prompt goes to an agent that reads files
        on this machine, so the image is kept here and the text names its path."""
        path = await asyncio.to_thread(save_clipboard_png, data)
        reference = f'@"{path}"' if any((char.isspace() for char in str(path))) else f'@{path}'
        return ' ' + reference + ' '

    def append_to_draft(self, suffix: str) -> None:
        """An edit of the retained document, between two checkpoints of its undo history."""
        editor = self.prompt_text_area
        editor.history.checkpoint()
        editor.insert(suffix, editor.document.end, maintain_selection_offset=True)
        editor.history.checkpoint()

    def show_failure(self, text: str) -> None:
        """Where this prompt's conversation tells a send failure."""
        self.conversation.show_send_failure(text)

    def watch_agent_binding(self) -> None:
        if self.is_mounted:
            self.sync_configuration()
            self.sync_session()

    def sync_configuration(self) -> None:
        """Render the original operational owners; no accepted selection lives here."""
        agent = self.agent_binding
        mode = agent.current_mode
        info = self.query_one(ModeInfo)
        info.display = mode is not None
        info.update(mode.name if mode is not None else "")
        info.tooltip = (
            Content.from_markup(
                "[b]$description[/]\n\n[dim](click to open mode switcher)",
                description=mode.description or mode.name,
            )
            if mode is not None
            else None
        )
        model = agent.configuration.model.selected
        agent_info = self.query_one(AgentInfo)
        agent_info.styles.pointer = "pointer" if model is not None else "default"
        agent_info.tooltip = (
            Content.from_markup(
                "[b]$description[/]\n\n[dim](click to search models)",
                description=model.description or model.value,
            )
            if model is not None
            else None
        )
        self.update_modes()
        self.model_switcher.configuration_changed()

    def enqueue_ask(self, ask: Ask) -> None:
        """Replace the textarea prompt with a menu of options.

        Args:
            ask: An `Ask` instance which contains a question and responses.
        """
        self.ask_queue.append(ask)
        if self._ask is None:
            self._ask = self.ask_queue.pop(0)

    def remove_ask(self, ask: Ask) -> None:
        """Retire one exact request after its controller has stopped waiting."""
        if self._ask is ask:
            self._ask = self.ask_queue.pop(0) if self.ask_queue else None
        else:
            self.ask_queue = [
                pending for pending in self.ask_queue if pending is not ask
            ]

    def present_dialog(self, spec, callback=None) -> None:
        """Replace the text editor with a structured interactive dialog until answered."""
        def _done(outcome) -> None:
            self.query_one(TextPrompt).display = self._ask is None
            self.app.input_attention.release(self.interactive_dialog)
            self.refresh(layout=True)
            if self._ask is None and self.is_mounted:
                self.prompt_text_area.focus()
            if callback is not None:
                callback(outcome)

        self.query_one(TextPrompt).display = False
        self.app.input_attention.require(self.interactive_dialog)
        self.interactive_dialog.open_dialog(spec, _done)
        self.refresh(layout=True)

    def remove_dialog(self, spec) -> None:
        """Retire `spec` if it is still the active dialog."""
        if self.interactive_dialog.dialog_spec is spec:
            self.interactive_dialog.withdraw_dialog(spec)
            self.query_one(TextPrompt).display = self._ask is None
            self.app.input_attention.release(self.interactive_dialog)
            self.refresh(layout=True)
            if self._ask is None and self.is_mounted:
                self.prompt_text_area.focus()

    @on(events.Click, ModeInfo.__name__)
    def on_mode_info_click(self):
        self.mode_switcher.focus()

    @on(events.Click, AgentInfo.__name__)
    def on_agent_info_click(self):
        self.model_switcher.focus()

    def update_modes(self) -> None:

        agent = self.agent_binding
        mode_list = sorted(agent.available_modes, key=lambda mode: mode.name.lower())
        current = agent.current_mode
        columns = Columns("auto", "auto", "flex")
        for mode in mode_list:
            columns.add_row(
                Content.styled("✔", "$text-success") if mode is current else "",
                Content.from_markup("[bold]$mode[/]", mode=mode.name),
                Content.styled(mode.description or "", "dim"),
            )
        self.mode_switcher.set_options(
            [Option(row, id=mode.value) for row, mode in zip(columns, mode_list)]
        )
        if current is not None:
            self.mode_switcher.highlighted = self.mode_switcher.get_option_index(
                current.value
            )

    def sync_queue(self) -> None:
        """A draft prompt has no delivery queue controls to sync."""

    @on(events.Mount)
    def on_mount(self) -> None:
        self.sync_configuration()
        self.sync_session()
        self.sync_input_controls()
        self.call_after_refresh(self.sync_queue)

    @on(messages.SendPromptNow)
    async def on_send_prompt_now(self, event):
        event.stop()
        # Widget.focus() defers its focus change to the screen queue. Submission
        # can overtake it and fail the TextArea's has_focus guard after a click.
        self.screen.set_focus(self.prompt_text_area)
        await self.prompt_text_area.run_action("submit_now")

    def sync_session(self) -> None:
        if not self.is_mounted or self._pruning:
            return
        self.watch_agent_info(self.agent_info)

    def watch_agent_info(self, agent_info: Content) -> None:
        if not self.is_mounted or self._pruning:
            return
        self.query_one(AgentInfo).update(self.input_decision.agent_info(agent_info, Content))

    def watch_shell_mode(self) -> None:
        self.update_prompt()
        self.prompt_container.refresh_paint()
        self.watch_working_directory(self.working_directory)

    def compute_display_directory(self) -> str:
        return self.working_directory if self.shell_mode else str(self.project_path.path)

    def watch_working_directory(self, working_directory: str) -> None:
        if not working_directory:
            return
        self.directory_bounds = (
            OutsideProject
            if self.shell_mode and not Path(working_directory).is_relative_to(self.project_path.path)
            else InsideProject
        )

    def watch_directory_bounds(self, bounds: type[DirectoryBounds]) -> None:
        bounds.entered(self)
        self.query_one(PromptPath).update_node_styles()

    @on(events.Unmount)
    def on_unmount(self) -> None:
        self.app.input_attention.release(self)

    def watch__ask(self, ask: Ask | None) -> None:
        self.question.display = ask is not None
        self.query_one(TextPrompt).display = ask is None
        self.refresh(layout=True)
        if ask is None:
            self.app.input_attention.release(self)
            self.prompt_text_area.focus()
            self.refresh_bindings()  # The screen's keys change with the question gone.
        else:
            self.app.input_attention.require(self)
            self.question.update(ask)
            self.question.focus()

    def place_input_box(self) -> None:
        """Prompt parts read their room from the input box setting when laid out."""
        for part in self.walk_children():
            part.refresh(layout=True)
        self.refresh(layout=True)

    def update_prompt(self):
        editor = self.prompt_text_area
        shell = self.shell_mode
        editor.placeholder = (
            Content.from_markup(
                "Enter shell command\t[r]▌esc▐[/r] prompt mode"
            ).expand_tabs(8)
            if shell
            else self.settings.ui.input.placeholder
        )
        editor.highlight_language = ShellHighlight if shell else MarkdownHighlight
        self.prompt_label.refresh()

    def enter_insert(self) -> None:
        """Vim `i`: ready the prompt for text entry, where the reader already is.

        Typing is not reading: somebody scrolled up to quote or check something and
        then pressed `i` to answer it, so this keeps their place instead of jumping
        the transcript to the latest message under them.

        Textual composes the editor before it marks the prompt mounted, so a key
        pressed while a tab is still opening has no editor to act on yet.
        """
        if not self.is_mounted:
            return
        self.prompt_text_area.editing_mode.enter_text(self.prompt_text_area)
        self.conversation.focus_prompt(scroll_end=False)

    @property
    def typing_target(self) -> Widget | None:
        """The control typed text belongs to, or None while Textual is still composing this prompt.

        `question` and `prompt_text_area` are lazy queries, so asking one before the children
        exist raised `NoMatches: No nodes match 'Question' on Prompt()` out of
        `Conversation.initialize_view` while a tab was opening. Whether the controls exist yet
        is this prompt's own fact: `enter_insert` already answers it with `is_mounted`, and the
        callers below act on the same answer instead of querying a prompt that has no children.
        """
        if not self.is_mounted:
            return None
        if self.interactive_dialog.display:
            return self.interactive_dialog
        return self.question if self.question.display else self.prompt_text_area

    def focus(self, scroll_visible: bool = True) -> Self:
        """Focus the control typed text belongs to; a prompt still composing has none."""
        target = self.typing_target
        if target is not None:
            target.focus(scroll_visible=scroll_visible)
        return self

    def append(self, text: str) -> None:
        self.query_one(HighlightedTextArea).insert(
            text, maintain_selection_offset=False
        )

    def project_directory_updated(self) -> None:
        """Called when there may be new files."""
        self.path_search.invalidate_paths()

    @on(TextArea.Changed)
    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        self.update_prompt()
        self.sync_input_controls()

    @on(Question.Answer)
    def on_question_answer(self, event: Question.Answer) -> None:
        """An old prompt must not select an option on a successor request."""
        event.stop()
        ask = self._ask
        if ask is None or event.ask is not ask:
            return
        if (callback := ask.callback) is not None:
            callback(event.answer)
        self.set_timer(0.3, lambda: self.remove_ask(ask))

    def suggest(self, suggestion: str) -> None:
        if suggestion.startswith(self.text) and self.text != suggestion:
            self.prompt_text_area.suggestion = suggestion[len(self.text) :]

    def label_glyph(self) -> Content:
        return Content.styled(
            self.prompt_symbol(self.text, self.shell_mode),
            "$text-primary" if self.shell_mode else "$text-secondary",
        )

    def compose_completions(self) -> ComposeResult:
        for kind in CompletionPopup.members():
            if (popup := kind.for_prompt(self)) is not None:
                yield popup

    def compose_delivery_controls(self) -> ComposeResult:
        return ()

    def compose_info_popups(self) -> ComposeResult:
        for kind in ModelSwitcher.members():
            if (popup := kind.for_prompt(self)) is not None:
                yield popup

    def compose_agent_info(self) -> ComposeResult:
        yield AgentInfo()
        yield PromptPath().data_bind(path=Prompt.display_directory)

    def compose_mode_controls(self) -> ComposeResult:
        yield ModeSwitcher()
        yield ModeInfo("mode")

    def compose_attached(self) -> ComposeResult:
        """What the message being written carries; an agent prompt carries nothing."""
        return ()

    def compose(self) -> ComposeResult:
        yield from self.compose_completions()
        yield from self.compose_delivery_controls()
        yield from self.compose_attached()
        with PromptContainer():
            yield PromptQuestion()
            yield PromptDialog()
            editor = self.TEXT_AREA_CLASS(prompt=self).data_bind(
                shell_mode=Prompt.shell_mode,
                project_path=Prompt.project_path,
                working_directory=Prompt.working_directory,
                slash_commands=Prompt.slash_commands,
            )
            controls = InputControls(editor.editing_mode_label, *self.compose_input_controls())
            yield TextPrompt(self, PromptLabel(markup=False), editor, controls)
        yield from self.compose_info_popups()
        with InfoBar():
            yield QueueHint("", markup=False)
            yield from self.compose_agent_info()
            yield StatusLine(markup=False).data_bind(status=Prompt.status)
            yield from self.compose_mode_controls()

    def dismiss_control(self) -> None:
        if self.prompt_text_area.suggestion:
            self.prompt_text_area.suggestion = ""
            return
        if self.shell_mode:
            self.shell_mode = False
            return
        for popup in self.query(PromptPopup):
            if popup.is_open:
                popup.dismiss_control()
                return
        raise SkipAction()


class ConversationPrompt(Prompt):
    """A prompt bound to a conversation with primary send and queued-delivery controls."""

    def compose_input_controls(self) -> ComposeResult:
        yield PrimaryInputButton(self)

    def compose_delivery_controls(self) -> ComposeResult:
        yield QueueSummary("", markup=False)
        yield DeliveryControls()

    def sync_turn(self) -> None:
        if not self.is_mounted:
            return
        self.sync_input_controls()
        editor = self.prompt_text_area
        self.query_one(DeliveryControls).show(self.shows_delivery_preview and SubmitNowAction().available(editor))
        editor.refresh_bindings()

        self.conversation.queue_controls_changed()

    def sync_queue(self) -> None:
        """A queue change moves the turn's controls and the summary; the agent it talks to is unchanged."""
        if self.is_mounted:
            self.sync_turn()
            self._update_queue_summary()

    def _update_queue_summary(self) -> None:
        text = self.queue_summary
        summary = self.query_one(QueueSummary)
        summary.display = bool(text)
        summary.tooltip = "Show queued messages and delivery status."
        summary.update(Content(text))
        hint = self.queue_hint
        held = self.query_one(QueueHint)
        held.display = bool(hint)
        held.update(Content(hint))

    def sync_session(self) -> None:
        if not self.is_mounted or self._pruning:
            return
        super().sync_session()
        self.sync_turn()


class PlainMessagePrompt(Prompt):
    """Plain text/Markdown message composer without agent mode or path-completion chrome."""

    TEXT_AREA_CLASS = MessageTextArea

    def __init__(self, *, placeholder: str | None = None, **kwargs):
        self.simple_placeholder = placeholder
        super().__init__(**kwargs)

    @property
    def supports_completion(self) -> bool:
        return False

    def sync_configuration(self) -> None:
        pass

    def watch_agent_info(self, agent_info: Content) -> None:
        if self.is_mounted and not self._pruning:
            self.update_prompt()

    def project_directory_updated(self) -> None:
        pass

    def update_prompt(self) -> None:
        self.prompt_text_area.placeholder = self.simple_placeholder or (
            f"Message {self.agent_info.plain or 'thread'}"
        )
        self.prompt_text_area.highlight_language = MarkdownHighlight
        self.prompt_label.refresh()

    def compose_info_popups(self) -> ComposeResult:
        return ()

    def compose_agent_info(self) -> ComposeResult:
        return ()

    def compose_mode_controls(self) -> ComposeResult:
        return ()

    def compose_completions(self) -> ComposeResult:
        if (popup := SlashComplete.for_prompt(self)) is not None:
            yield popup

    def capture_composer_draft(self) -> ComposerDraft:
        return replace(
            super().capture_composer_draft(),
            placeholder=self.simple_placeholder or "",
        )

    def rebind_conversation(self, host: ComposerPoolHost, draft: ComposerDraft) -> None:
        self.simple_placeholder = draft.placeholder or host.composer_placeholder or None
        super().rebind_conversation(host, draft)


class MessagePrompt(MessagePromptComposer, PlainMessagePrompt, ConversationPrompt):
    attached = getters.query_one(AttachedFiles)

    def compose_input_controls(self) -> ComposeResult:
        yield AttachInputButton(self)
        yield from super().compose_input_controls()

    def show_files_offered(self) -> None:
        """Attach's key is offered (`AttachFileAction.available`) only while the bus takes files."""
        self.refresh_bindings()
        self.sync_input_controls()

    def compose_attached(self) -> ComposeResult:
        files = AttachedFiles()
        files.display = False
        yield files

    def pick_in_window(self) -> None:
        """A terminal's window is a file browser over the whole disk, opened at the project."""
        self.app.push_screen(FileBrowserScreen(self, self.project_path.path))

    def pick_by_path_search(self) -> None:
        self.app.push_screen(PathSearchScreen(self, self.project_path.path))

    def show_attached(self) -> None:
        self.attached.show(self)


class MailboxPrompt(MessagePrompt):
    """A CLI thread's composer shows its project; Core's status line names the model, read-only."""

    def compose_agent_info(self) -> ComposeResult:
        yield PromptPath().data_bind(path=Prompt.display_directory)
