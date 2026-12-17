"""A form over an ObjectState, laid out the way formbridge reads its declarations."""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping

from formbridge.animation.flash_coordinator import FlashCoordinator, FlashSurface
from formbridge.forms.declared_fields import DeclaredField
from formbridge.forms.parameter_info_types import ParameterInfo
from formbridge.forms.value_editing import ValueEditing
from objectstate import ObjectState
from rich.style import Style
from textual import events, lazy, on
from textual.app import ComposeResult
from textual.color import Color
from textual.content import Content
from textual.geometry import Spacing
from textual.layouts.stream import StreamLayout
from textual.timer import Timer
from textual.widget import Widget
from ui_theme.scheme import (
    ErrorColour,
    MutedColour,
    PrimaryColour,
)

from toad.form_family import FieldViews, GroupFields
from toad.forms.editors import ValueEditor
from toad.native_style import StableVerticalScroll, StaticView, VerticalWidgetView
from typing import ClassVar
from formbridge.forms.form_following import FollowedValueView
from formbridge.forms.form_following import FollowingForm


class TextualFlashSurface(FlashSurface):
    """Drives ``FlashCoordinator`` ticks on a Textual ``Widget`` and paints RGBA overlays."""

    def __init__(
        self,
        host: Widget,
        *,
        coordinator: FlashCoordinator | None = None,
    ) -> None:
        self._host = host
        self._timer: Timer | None = None
        self.coordinator = coordinator if coordinator is not None else FlashCoordinator()
        self._targets: dict[str, object] = {}
        self._painted_keys: set[str] = set()
        self.coordinator.register_surface(self)

    def bind_targets(self, targets: Mapping[str, object]) -> None:
        """Replace the key-to-target map tracked by this surface."""
        removed = self._painted_keys - targets.keys()
        for key in removed:
            target = self._targets.get(key)
            if target is not None:
                self.clear_target_flash(target)
        self._painted_keys.difference_update(removed)
        self._targets = dict(targets)

    def queue_flash(self, keys: Iterable[str]) -> None:
        """Start one synchronized flash cohort for ``keys`` on this surface's coordinator."""
        self.coordinator.queue_flash_batch(keys)

    def visible_recipients(self, keys: Collection[str]) -> set[tuple[int, str]]:
        recipients: set[tuple[int, str]] = set()
        for key in keys:
            target = self._targets.get(key)
            if target is not None and self.target_visible(target):
                recipients.add((id(target), key))
        return recipients

    def on_flash_frame(self, active_rgba: Mapping[str, tuple[int, int, int, int]]) -> None:
        finished = self._painted_keys - active_rgba.keys()
        for key in finished:
            target = self._targets.get(key)
            if target is not None:
                self.clear_target_flash(target)
        self._painted_keys.difference_update(finished)

        for key, rgba in active_rgba.items():
            target = self._targets.get(key)
            if target is None or not self.target_visible(target):
                continue
            self.paint_target_rgba(target, rgba)
            self._painted_keys.add(key)
            self.coordinator.acknowledge_painted((id(target), key), key, rgba[3])

    def dispose(self) -> None:
        """Clear all active tints and detach from the coordinator."""
        for key in tuple(self._painted_keys):
            target = self._targets.get(key)
            if target is not None:
                self.clear_target_flash(target)
        self._painted_keys.clear()
        self.coordinator.unregister_surface(self)
        self._targets.clear()

    def color_for_key(
        self, key: str, default_rgb: tuple[int, int, int]
    ) -> tuple[int, int, int]:
        del key
        # Toad's Textual hosts are all `ThemedApp`s; the flash is their primary colour.
        if self._host.is_mounted:
            rgb = self._host.app.colours.colour(PrimaryColour)
            return (rgb.r, rgb.g, rgb.b)
        return default_rgb

    def schedule_tick(self, interval_ms: int, callback: Callable[[], None]) -> None:
        self.stop_tick()
        if not self._host.is_mounted:
            return
        self._timer = self._host.set_interval(max(0.008, interval_ms / 1000.0), callback)

    def stop_tick(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    @staticmethod
    def _mounted_widget(target: object) -> Widget | None:
        return target if isinstance(target, Widget) and target.is_mounted else None

    def target_visible(self, target: object) -> bool:
        widget = self._mounted_widget(target)
        return widget is not None and bool(widget.display)

    def paint_target_rgba(
        self, target: object, rgba: tuple[int, int, int, int]
    ) -> None:
        widget = self._mounted_widget(target)
        if widget is None:
            return
        red, green, blue, alpha = rgba
        widget.styles.background = Color(red, green, blue, alpha / 255.0)

    def clear_target_flash(self, target: object) -> None:
        widget = self._mounted_widget(target)
        if widget is None:
            return
        widget.styles.background = None


class FieldTitle(StaticView):
    padding = Spacing(0, 0, 0, 1)
    text_style = Style(bold=True)


class FieldHelp(StaticView):
    padding = Spacing(0, 0, 0, 1)
    margin = Spacing(0, 0, 1, 0)

    @property
    def paint_foreground(self):
        return self.app.colours.colour(MutedColour)


class FieldRefusal(FieldHelp):
    @property
    def paint_foreground(self):
        return self.app.colours.colour(ErrorColour)


class GroupTitle(StaticView):
    padding = Spacing(0, 0, 0, 1)

    @property
    def paint_foreground(self):
        return self.app.colours.colour(GroupFields.heading_colour)


class FieldView(FieldViews, VerticalWidgetView):
    """One parameter of a form, shown the way its formbridge kind asks for."""

    def __init__(self, field: DeclaredField) -> None:
        super().__init__()
        self.field = field

    @property
    def margin(self) -> Spacing:
        return Spacing(0, 0, 0 if self.last_child else 1, 0)

    @classmethod
    def family(cls):
        return FieldView

    def show_field(self, shown: bool) -> None:
        self.display = shown

    @abstractmethod
    def values(self) -> Iterator[ValueView]:
        """The views below this one that hold a single value."""


class ValueView(FollowedValueView, FieldView, shows=(ParameterInfo,)):
    """A field with one value: its label, its help and the editor for its kind."""

    CHANGED_MARK: ClassVar[str] = " ●"
    editor: ValueEditor

    def __init__(self, field: DeclaredField) -> None:
        super().__init__(field)
        self.editor = self.editor_for(ValueEditor)
        self.title = FieldTitle(field.label)
        self.refusal = FieldRefusal("", markup=False)
        self.refusal.display = False

    def compose(self) -> ComposeResult:
        yield self.title
        yield FieldHelp(self.description())
        yield self.editor
        yield self.refusal

    @on(ValueEditor.Feedback)
    def show_feedback(self, message: ValueEditor.Feedback) -> None:
        message.stop()
        self.refusal.update(message.text)
        self.refusal.display = bool(message.text)

    def description(self) -> Content:
        help = Content.from_markup(self.field.help)
        if accepts := self.accepts_text:
            help = Content.assemble(help, (f"\n{accepts}", "$text-secondary"))
        return Content.assemble(help, (self.editor.default_note(), "$text-secondary"))

    @property
    def refused(self) -> bool:
        """Whether this native editor is refusing what was typed."""
        return bool(self.editor.feedback)

    def mark(self, changed: bool) -> None:
        """Say on the title whether the value differs from the saved one."""
        self.title.update(Content.assemble(self.field.label, (self.changed_mark(changed), "$text-warning")))

    def editor_for(self, editors: type[ValueEditing]) -> ValueEditing:
        """This field's editor from a frontend's editor family."""
        return editors.declared_for(self.field)

    @property
    def accepts_text(self) -> str:
        """The declared bounds as help: `accepts: >= 1`; empty when unbounded."""
        bounds = self.field.bounds_text
        return f"accepts: {bounds}" if bounds else ""

    def changed_mark(self, changed: bool) -> str:
        """What follows the label when the value differs from the saved one."""
        return self.CHANGED_MARK if changed else ""

    def filter(self, term: str) -> bool:
        shown = term in self.field.search_text
        self.show_field(shown)
        return shown


class FormViewport(StableVerticalScroll, can_focus=False):
    """Bounded dialogs scroll their fields here, leaving their actions outside."""


class InlineFormView(FollowingForm, VerticalWidgetView):
    """An intrinsically sized form; its containing panel owns scrolling."""

    flash_surface: TextualFlashSurface

    field_family = FieldView

    parts: list[FieldView]

    DEFAULT_LAYOUT = StreamLayout

    def __init__(self, state: ObjectState, parts: list[FieldView]) -> None:
        super().__init__()
        self.state = state
        self.parts = parts
        self.build_index()
        self.flash_surface = TextualFlashSurface(self)
        self.flash_surface.bind_targets(self.values)
        self.listen(events.Mount, self._mount_follow)
        self.listen(events.Unmount, self._unmount_follow)

    def _mount_follow(self, event: events.Mount) -> None:
        lazy.Reveal.reveal(self, list(self.parts))
        self.follow_state()

    def _unmount_follow(self, event: events.Unmount) -> None:
        self.leave_state()

    def repaint_editor(self, editor: ValueEditing) -> None:
        ve: ValueEditor = editor  # type: ignore[assignment]
        if ve.is_mounted:
            ve.paint_value()

    def values_changed(self, paths: set[str]) -> None:
        changed = paths & self.values.keys()
        for path in changed:
            self.repaint_editor(self.values[path].editor)
        if changed:
            self.flash_surface.queue_flash(changed)

    def leave_state(self) -> None:
        super().leave_state()
        self.flash_surface.dispose()

    @classmethod
    def whole(cls, state: ObjectState):
        """Every shown field of the state on one form."""
        return cls(state, cls.field_family.of(state))

    def filter(self, term: str) -> None:
        self.filter_parts(term)
