from __future__ import annotations

from time import monotonic
from typing import ClassVar

from rich.style import Style
from textual.app import ComposeResult
from textual.content import Content
from textual.css.native import DeclaresTheme, NativeDeclaration, Variable
from textual.css.styles import Styles
from textual.reactive import reactive
from textual.view import AUTO, FILL
from textual import containers
from textual.widgets import Static
from toad.widgets.sidebar_panel import SidebarPanelWidget
from ui_theme.scheme import PrimaryColour

from toad.block_navigation import ConversationBlock
from toad.native_style import AutoHeight, PrimaryText, RightPadding
from toad.plan import PlanDisplayState, PlanItem, PlanStatus, PlanView
from textual.widget import Widget


class NoPlan(Static):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.text_style = Style(dim=True, italic=True)


class PlanStatusCell(PrimaryText, Widget):
    """A cell of one plan entry shows as strongly as that entry's status says."""

    status: type[PlanStatus]

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.opacity = self.status.opacity


class PlanMarker(PlanStatusCell, Static):
    ALLOW_SELECT = False

    def __init__(self, status: type[PlanStatus], marker: str) -> None:
        self.status = status
        super().__init__(Content(marker))


class Completion(DeclaresTheme):
    """Whether the text reads as done; each member owns that look."""

    native_theme: ClassVar[tuple[NativeDeclaration, ...]] = ()
    text_style: ClassVar[str] = "none"


class Incomplete(Completion):
    pass


class Complete(PrimaryText, Completion):
    text_style = "strike"


class PlanText(PlanStatusCell, AutoHeight):
    strike_time: reactive[float | None] = reactive(None)
    completion: type[Completion] = Incomplete

    def __init__(self, entry: PlanItem) -> None:
        self.status = entry.status
        self.content = Content(entry.content)
        super().__init__()

    def native_declarations(self) -> tuple[NativeDeclaration, ...]:
        return (*super().native_declarations(), *self.completion.declared_theme())

    def complete(self, *, animated: bool = False) -> None:
        """Own native completion paint and schedule animation after layout."""
        if animated:
            self.call_after_refresh(self.strike)
        else:
            self.completion = Complete
            self.styles.text_style = self.completion.text_style
            self.update_node_styles()

    def strike(self) -> None:
        self.strike_time = monotonic()
        self.auto_refresh = 1 / 30

    def render(self) -> Content:
        content = self.content
        if self.strike_time is not None:
            position = int((monotonic() - self.strike_time) * 70)
            content = content.stylize("strike $text-primary", 0, position)
            if position > len(content):
                self.auto_refresh = None  # type: ignore[assignment]
        return content


class Plan(
    PlanView,
    RightPadding,
    AutoHeight,
    ConversationBlock,
    SidebarPanelWidget,
    containers.Grid,
):
    """The agent's plan; the sidebar draws it flush with its panel."""

    native_theme = (NativeDeclaration.of(Styles.color, Variable(PrimaryColour.name)),)

    entries: reactive[list[PlanItem]] = reactive(list, recompose=True)

    def __init__(self, entries: list[PlanItem]):
        self._state = PlanDisplayState(entries=list(entries))
        super().__init__()
        self.set_reactive(Plan.entries, entries)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.grid_size_columns = 2
        self.styles.grid_columns = (AUTO, FILL)
        self.styles.grid_rows = (AUTO,)
        self.styles.border_title_align = "center"

    def watch_entries(self, old_entries: list[PlanItem], new_entries: list[PlanItem]) -> None:
        self._state.update(new_entries)

    def compose(self) -> ComposeResult:
        if not self.entries:
            yield NoPlan(self.empty_plan_text)
            return
        for marker, entry in self.plan_rows(self.entries):
            status = entry.status
            yield PlanMarker(status, marker)
            yield (text := PlanText(entry))
            status.present_textual(text, self._state, entry)


class ConversationPlan(Plan):
    """A plan posted in the conversation stands apart from the messages around it."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.margin = (1, 0, 1, 0)
