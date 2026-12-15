from __future__ import annotations

from toad.client.model_picker_core import (
    KeepsHighlight,
    ModelSelectionCore,
    RankedModel,
    ResetsHighlight,
    RowPresenter,
)

from formbridge.key_declarations import TextEntryMode
from textual import events, getters, on, work
from textual.app import ComposeResult
from textual.containers import VerticalGroup
from textual.content import Content
from textual.css.native import Keyword, NativeDeclaration, Variable
from textual.css.styles import Styles

from textual.reactive import var
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option, OptionListComponent
from ui_theme.scheme import (
    BackgroundColour,
    BlockCursorBackgroundColour,
    BlockCursorForegroundColour,
    BlockCursorTextStyle,
    PrimaryColour,
)

from toad.core_event_carrier import CoreEventReceiver
from toad.native_style import (
    AutoHeight,
    Borderless,
    DialogMaxHeight,
    EllipsisOverflow,
    MutedText,
    NoPadding,
    NoWrap,
    OneRow,
    PointerCursor,
    SecondaryText,
    SidePadding,
    SpacedAround,
    StableGutter,
)
from toad.widget_actions import (
    Activates,
    CyclesFocus,
    DismissibleControl,
    FocusAction,
    ForwardsCursor,
    PriorityActions,
    Submits,
    WidgetAction,
)
from toad.widgets.prompt_popup import PaddedOptionRows
from toad.widgets.selection import InlineSelection, SelectionOptionList


class ConnectProvider(
    InlineSelection,
    Activates,
    CoreEventReceiver,
    SecondaryText,
    OneRow,
    SidePadding,
    PointerCursor,
    Static,
    can_focus=True,
):


    def __init__(self):
        super().__init__("Connect a provider…", markup=False)


    def activate(self):
        self.query_ancestor(ModelSelection).connect_provider()


class ClearModelSearchAction(WidgetAction):
    """Clear the model search query."""
    keys = {TextEntryMode: ("ctrl+u",)}
    priority = True

    async def apply(self, context: ModelSelection) -> None:
        context.search_input.clear()


class ModelCount(MutedText, AutoHeight, SidePadding, Static):

    """Its look is its bases."""


class ModelSearchInput(
    PriorityActions,
    CyclesFocus,
    Input,
    scopes={PriorityActions: (FocusAction,)},
):
    """Search text owns Tab traversal to the popup's next declared control."""

    @on(events.Key)
    async def cycle_focus_key(self, event: events.Key) -> None:
        for declaration in FocusAction.members_with(FocusAction):
            for binding in self.active_declared_bindings(declaration):
                if binding.key == event.key:
                    event.stop()
                    await binding.run(self.app, self)
                    return


class ModelOptionList(
    DialogMaxHeight,
    StableGutter,
    Borderless,
    AutoHeight,
    NoPadding,
    NoWrap,
    EllipsisOverflow,
    PaddedOptionRows,
):
    native_components = {
        OptionListComponent.OPTION_HIGHLIGHTED: (
            NativeDeclaration.of(Styles.background, Variable(BlockCursorBackgroundColour.name)),
            NativeDeclaration.of(Styles.color, Variable(BlockCursorForegroundColour.name)),
            NativeDeclaration.of(Styles.text_style, Variable(BlockCursorTextStyle.name)),
        ),
    }


class ModelOptionRows(RowPresenter):
    """A picker's rows as Textual options: a model row picks its model, a heading picks nothing."""

    def __init__(self) -> None:
        self.options: list[Option] = []

    def model_row(self, entry: RankedModel) -> None:
        model = entry.choice
        label = Content.assemble(
            ("✓ " if entry.is_current else "  ", "$text-success"),
            (model.name, "bold"),
            (" · recent" if entry.is_recent else "", "dim"),
        )
        label += Content.styled(entry.identity_detail, "dim")
        if entry.will_fork:
            label += Content.styled(" · ↪ forks", "$text-warning")
        self.options.append(Option(label, id=model.value))

    def heading_row(self, text: str) -> None:
        self.options.append(Option(Content.styled(text, "bold $text-primary"), disabled=True))


class SelectionBounds:
    def apply_native_layout(self) -> None:
            super().apply_native_layout()
            self.styles.constrain_x = "inside"
            self.styles.constrain_y = "inflect"
            self.styles.width = 80
            self.styles.max_width = "100%"
            self.styles.max_height = "80vh"


class ModelSelection(
    ModelSelectionCore,
    SelectionBounds,
    SpacedAround,
    PriorityActions,
    ForwardsCursor,
    Submits,
    DismissibleControl,
    CoreEventReceiver,
    AutoHeight,
    NoPadding,
    VerticalGroup,
    actions=(ClearModelSearchAction,),
    scopes={PriorityActions: (ClearModelSearchAction,)},
):
    """Search, recents and provider connection shared by prompt and creation views."""
    BINDING_GROUP_TITLE = "Model search"
    native_theme = (
        NativeDeclaration.of(Styles.border, Keyword("round"), Variable(PrimaryColour.name)),
        NativeDeclaration.of(Styles.background, Variable(BackgroundColour.name)),
    )

    search_input = getters.query_one(Input)
    option_list = getters.query_one(SelectionOptionList)
    history_scope = var("")

    def __init__(self):
        super().__init__()
        self.init_model_selection()

    @property
    def selection_active(self) -> bool:
        return self.is_attached

    def compose_content(self) -> ComposeResult:
        yield ModelSearchInput(compact=True)
        yield ModelCount("", markup=False)
        options = ModelOptionList()
        options.can_focus = False
        yield options
        yield ConnectProvider()

    def configuration_changed(self) -> None:
        if self.is_mounted and self.selection_active:
            self.filter_models(KeepsHighlight())

    def focus_content(self, scroll_visible: bool) -> None:
        self._open_generation += 1
        self.refilter = ResetsHighlight()
        self.recent_ids = []
        with self.search_input.prevent(Input.Changed):
            self.search_input.value = ""
        self.filter_models(self.refilter)
        self.search_input.focus(scroll_visible=False)
        self.load_recents(self._open_generation, self.history_scope)

    @work(exclusive=True)
    async def load_recents(self, generation: int, scope: str) -> None:
        recent = await self.recent_choices(scope)
        self.apply_recents(generation, scope, recent)

    def search_query(self) -> str:
        return self.search_input.value

    def restart_search(self) -> None:
        with self.search_input.prevent(Input.Changed):
            self.search_input.value = ""
        self.search_input.focus(scroll_visible=False)

    def highlighted_model_id(self) -> str | None:
        highlighted = self.option_list.highlighted_option
        return highlighted.id if highlighted is not None else None

    def begin_model_rows(self) -> ModelOptionRows:
        return ModelOptionRows()

    def commit_model_rows(
        self,
        presenter: ModelOptionRows,
        highlighted_index: int | None,
        summary: str,
    ) -> None:
        # Only the user moves the highlight with an OptionHighlighted; see on_option_highlighted.
        with self.option_list.prevent(OptionList.OptionHighlighted):
            self.option_list.set_options(presenter.options)
            self.option_list.highlighted = highlighted_index
        self.query_one(ModelCount).update(summary)
        self.search_input.placeholder = self.search_placeholder
        self.query_one(ConnectProvider).disabled = not self.can_connect_provider

    @on(Input.Changed)
    def on_search_changed(self, event: Input.Changed):
        event.stop()
        self.search_changed()

    @on(Input.Submitted)
    def on_search_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.submit()

    @on(OptionList.OptionHighlighted, SelectionOptionList.__name__)
    def on_option_highlighted(self, event: OptionList.OptionHighlighted):
        """Arrow keys and the pointer: filter_models moves the highlight without this event."""
        event.stop()
        self.note_highlight_moved()

    @on(OptionList.OptionSelected, SelectionOptionList.__name__)
    def on_option_selected(self, event: OptionList.OptionSelected):
        event.stop()
        if event.option_id is not None:
            self.select_model(event.option_id)

    def submit(self):
        connect = self.query_one(ConnectProvider)
        if connect.has_focus:
            connect.activate()
            return
        super().submit()
