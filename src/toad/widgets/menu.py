from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from formbridge.key_declarations import TextEntryMode
from formbridge.key_declarations import KeyInvocation, KeymapClaim
from textual.binding import BindingsMap, ModeBinding


from textual import on
from textual.app import ComposeResult
from textual.css.native import Keyword, NativeDeclaration, Variable
from textual.css.styles import Styles
from toad.widget_actions import DismissibleControl
from textual.message import Message
from textual.widgets import ListView, Label
from textual.widget import Widget
from textual.layouts.horizontal import HorizontalLayout

from ui_theme.scheme import AccentColour, ForegroundColour

from toad.app_node import ToadNode
from toad.native_style import (
    AutoHeight,
    AutoWidth,
    Bold,
    FillAutoHeight,
    FillWidth,
    RightPadding,
    ScreenOverlay,
    SidePadding,
    TransparentBackground,
)
from toad.menus import MenuCommand, MenuConversation, MenuOwner
from toad.widgets.non_selectable_label import NonSelectableLabel
from toad.client.block_menu import BlockMenu
from toad.tone_paint import UntintedTonePaint
from textual.events import Mount
from textual.events import Blur
from textual.widgets import ListItem
from textual import events



class MenuBinding(ModeBinding):
    """A block-menu command's key, in the mode the menu is open in."""

    action: MenuCommand

    @property
    def invocation(self) -> KeyInvocation:
        return type(self.action)

    @classmethod
    def of(cls, command: MenuCommand, mode: type[TextEntryMode]) -> tuple[ModeBinding, ...]:
        return tuple(
            binding
            for key in type(command).default_keys()
            for binding in cls(
                key=key,
                action=command,
                mode=TextEntryMode,
                description=command.description,
                show=False,
            ).for_mode(mode)
        )

class MenuKey(RightPadding, Bold, NonSelectableLabel):
    """Its look is its bases."""


class MenuDescription(FillWidth, NonSelectableLabel):
    """Its look is its bases."""


class MenuOption(FillAutoHeight, SidePadding, ListItem, ToadNode):
    ALLOW_SELECT = False
    DEFAULT_LAYOUT = HorizontalLayout

    def __init__(self, command: MenuCommand) -> None:
        self.command = command
        super().__init__()

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.overflow_x = self.styles.overflow_y = "auto"
        self.styles.expand = "optimal"

    def compose(self) -> ComposeResult:
        yield MenuKey(" ")
        yield MenuDescription(self.command.description)

    def refresh_key(self) -> None:
        keys = BlockMenu.command_keys(self.command, self.app.settings)
        self.query_one(MenuKey).update(Menu.input_modality.menu_keys(keys) or " ")


    @on(events.Enter)
    @on(events.Leave)
    def on_enter_or_leave(self, event: events.Enter | events.Leave) -> None:
        event.prevent_default()
        event.stop()

    @on(events.MouseMove)
    def on_mouse_move(self, event: events.MouseMove) -> None:
        self._select_pointer()

    def _select_pointer(self) -> None:
        if isinstance(self.parent, ListView):
            self.parent.index = self.parent.children.index(self)


class Menu(
    BlockMenu,
    DismissibleControl,
    UntintedTonePaint,
    TransparentBackground,
    AutoWidth,
    AutoHeight,
    ScreenOverlay,
    ListView,
    MenuOwner,
    can_focus=True,
):

    native_theme = (NativeDeclaration.of(Styles.color, Variable(ForegroundColour.name)), NativeDeclaration.of(Styles.border, Keyword("round"), Variable(AccentColour.name)))

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.margin = (1, 1)
        self.styles.max_width = "100%"
        self.styles.position = "absolute"
        self.styles.constrain_x = self.styles.constrain_y = "inside"

    @dataclass
    class OptionSelected(Message):
        """The user selected on of the options."""

        menu: Menu
        command: MenuCommand

    def __init__(self, conversation: MenuConversation, owner: Widget,
                 commands: Sequence[MenuCommand], *args, focus_owner: Widget, **kwargs) -> None:
        self.conversation = conversation
        self.block = owner
        self._focus_owner = focus_owner
        self._commands = self.ordered(commands)
        super().__init__(*args, **kwargs)

    @classmethod
    def keymap_claims(cls, mode: type[TextEntryMode]) -> tuple[KeymapClaim, ...]:
        return (
            *super().keymap_claims(mode),
            *(KeymapClaim(declaration, declaration.default_keys())
              for declaration in MenuCommand.members_with(MenuCommand)),
        )

    def binding_map(self, mode: type[TextEntryMode]) -> BindingsMap:
        return BindingsMap.merge((super().binding_map(mode), BindingsMap(
            binding for command in self._commands for binding in MenuBinding.of(command, mode))))

    def _insert_options(self) -> None:
        self.extend(
            MenuOption(command) for command in self._commands
        )

    @on(Mount)
    def on_mount(self) -> None:
        self._insert_options()
        self.screen.bindings_updated_signal.subscribe(self, self.refresh_keys)
        self.call_after_refresh(self.refresh_keys)

    def refresh_keys(self, _screen: object = None) -> None:
        for option in self.query(MenuOption):
            option.refresh_key()

    async def activate_index(self, index: int) -> None:
        self.activate_command(self._commands[index])

    def activate_command(self, command: MenuCommand) -> None:
        self.post_message(self.OptionSelected(self, command))
        self.dismiss_control()

    def dismiss_control(self) -> None:
        if self.is_leaving:
            return
        if self.has_focus:
            self.screen.set_focus(self._focus_owner, scroll_visible=False)
        self.display = False
        self.remove()

    @on(Blur)
    def on_blur(self) -> None:
        self.dismiss_control()

    @on(ListView.Selected)
    async def on_list_view_selected(self, event: ListView.Selected) -> None:
        event.stop()
        await self.activate_index(event.index)
