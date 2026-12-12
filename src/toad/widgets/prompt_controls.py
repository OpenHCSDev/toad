from __future__ import annotations

from dataclasses import replace

from rich.text import Text as RichText
from textual import containers, on
from textual._paint_state import PaintState
from textual.content import Content
from textual.css.scalar import Scalar
from textual.geometry import Spacing
from textual.reactive import var
from textual.strip import Strip
from textual.style import Style
from textual.view import WidgetView
from textual.widget import Widget
from textual.widgets import Button, Label, OptionList
from textual.widgets.option_list import Option, OptionListComponent
from toad import messages
from toad.client.commands import ConversationCommands, OpensStatus
from toad.client.message_files import AttachedFileChip, MessagePromptComposer
from toad.client.prompt_composer import PromptComposer
from toad.client.prompt_stack import EditingModeBadge
from toad.client.queue_inspection import QueueDeliveryControls
from toad.core import input_events
from toad.core_event_carrier import CoreEventReceiver
from toad.native_style import (
    AutoHeight,
    AutoWidth,
    Borderless,
    ComposedWhenShown,
    EllipsisOverflow,
    HiddenOverflow,
    NoPadding,
    NoWrap,
    OneRow,
    PointerCursor,
    ScreenOverlay,
    SecondaryText,
    SideMargin,
    SidePadding,
    SpacedAround,
    StartsHidden,
)
from toad.setting_widget import SettingVisibility
from toad.tone_paint import TonePaint
from toad.widget_actions import Activates, DismissibleControl
from toad.widgets.path_search import LeftInsetPadding
from toad.widgets.prompt_popup import PaddedOptionRows
from toad.widgets.selection import ChangingText, InlineSelection
from ui_theme.scheme import PrimaryColour


class ModeSwitcher(
    SpacedAround,
    DismissibleControl,
    CoreEventReceiver,
    Borderless,
    StartsHidden,
    NoPadding,
    AutoWidth,
    AutoHeight,
    ScreenOverlay,
    HiddenOverflow,
    PaddedOptionRows,
):
    """Shown only while focused: it opens on focus and closes on blur."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.min_width = 12
        self.styles.max_width = 100
        self.styles.max_height = "50vh"
        self.styles.constrain_x = "inside"
        self.styles.constrain_y = "inflect"

    def watch_has_focus(self, has_focus: bool) -> None:
        super().watch_has_focus(has_focus)
        self.display = has_focus

    def _get_option_render(
        self, option: Option, style: Style, paint: PaintState
    ) -> list[Strip]:
        if (
            self.has_focus
            and self.highlighted is not None
            and option is self.options[self.highlighted]
        ):
            background = paint.background + self.app.colours.colour(
                PrimaryColour
            ).with_alpha(0.3).multiply_alpha(paint.opacity)
            base = paint.component_style(self, OptionListComponent.OPTION)
            style = replace(
                base, foreground=style.foreground, background=background, bold=False
            )
        return super()._get_option_render(option, style, paint)

    BINDING_GROUP_TITLE = "Mode switcher"

    @on(OptionList.OptionSelected)
    def on_option_selected(self, event: OptionList.OptionSelected):
        if event.option_id is not None:
            self.publish_core(input_events.ChangeMode(event.option_id))
        self.blur()

    def dismiss_control(self) -> None:
        self.blur()


class SendNow(
    InlineSelection,
    Activates,
    SecondaryText,
    PointerCursor,
    Label,
    can_focus=True,
):


    def activate(self):
        self.post_message(messages.SendPromptNow())


class StatusLine(
    OpensStatus,
    Activates,
    SettingVisibility,
    ChangingText,
    SecondaryText,
    PointerCursor,
    SideMargin,
    AutoWidth,
    OneRow,
    NoWrap,
    EllipsisOverflow,
    Label,
    can_focus=True,
    setting='ui.status_line',
):
    status: var[str | Content | RichText] = var("")

    @property
    def status_owner(self) -> ConversationCommands:
        return self.query_ancestor(ConversationCommands)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.text_align = "right"

    def watch_status(self, status: str | Content | RichText) -> None:
        self.update(status)
        self.tooltip = status


class DeliveryControls(
    LeftInsetPadding,
    TonePaint,
    QueueDeliveryControls,
    ComposedWhenShown,
    StartsHidden,
    OneRow,
    containers.HorizontalGroup,
):
    tone = PromptComposer.queue_tone
    """Shown while Enter queues behind a running turn; `QueueDeliveryControls` owns its text."""

    def shown_children(self) -> tuple[Widget, ...]:
        return Label(self.notice), SendNow(self.send_now_label)


class EditingModeLabel(EditingModeBadge, AutoWidth, OneRow, SidePadding, NoWrap, Label):
    """The input controls' badge; `EditingModeBadge` decides its text."""

    def show_mode_label(self, label: str) -> None:
        self.update(label)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.text_style = "reverse"


class InfoBar(
    SettingVisibility, WidgetView, containers.HorizontalGroup, setting="ui.info_bar"
):
    height = Scalar.parse("1")

    @property
    def margin(self):
        ui = self.settings.ui
        return Spacing(*ui.input.box.info_bar_margin(ui.footer))


class FileChip(AttachedFileChip, Button):
    """One attached file as Textual draws it; pressing it takes the file off the message."""

    def __init__(self, composer: MessagePromptComposer, position: int) -> None:
        self.show_file(composer, position)
        super().__init__(f"{self.caption} ✕", compact=True, tooltip="Remove from this message")

    @on(Button.Pressed)
    def pressed(self, event: Button.Pressed) -> None:
        event.stop()
        self.take_off()


class AttachedFiles(containers.HorizontalGroup):
    """The files the message being written carries, as chips above the text."""

    def show(self, composer: MessagePromptComposer) -> None:
        self.remove_children()
        self.mount_all(FileChip(composer, position) for position in range(len(composer.attached_files)))
        self.display = bool(composer.attached_files)
