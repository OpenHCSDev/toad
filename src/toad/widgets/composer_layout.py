from __future__ import annotations

from textual import containers
from textual.geometry import Offset, Region, Size, Spacing
from textual.layout import ArrangeResult, WidgetPlacement
from textual.layouts.horizontal import HorizontalLayout
from textual.widget import Widget
from textual.widgets import Label, TextArea
from toad.client.message_files import MessagePromptComposer
from toad.client.prompt_composer import ComposerPrimaryView, InputBox, PromptComposer
from toad.native_style import AutoWidth, OneRow, PointerCursor, SidePadding
from toad.prompt_actions import AttachFileAction
from toad.widget_actions import Activates


class PrimaryInputButton(ComposerPrimaryView, Activates, PointerCursor, SidePadding, AutoWidth, OneRow, Label):
    """A native trigger for the existing shared Send/Stop action."""

    def show_primary(self, glyph: str, title: str) -> None:
        self.update(glyph)
        self.tooltip = title

    def __init__(self, composer: PromptComposer) -> None:
        self.composer = composer
        super().__init__("", markup=False)
        self.sync_action()

    def sync_action(self) -> None:
        self.composer.primary_action.present(self)

    def activate(self) -> None:
        self.composer.primary_action.trigger(self.composer)


class AttachInputButton(Activates, PointerCursor, SidePadding, AutoWidth, OneRow, Label):
    """Open the message composer's existing file picker."""

    def __init__(self, composer: MessagePromptComposer) -> None:
        self.composer = composer
        super().__init__(AttachFileAction.glyph, markup=False)
        self.tooltip = AttachFileAction.title
        self.sync_availability()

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

