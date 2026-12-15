"""Toolkit-neutral sort-control state.

`SortControlBase[Order]` owns the current form (order + choices + placeholder) and
the polymorphic `update_order` / `sort_label` / `sort_tooltip` answers both
frontends share. Textual's `SortChoice` (widgets/session_sort.py) inherits it and
layers menu-opening + writer behaviour on top; Qt's `QtChannelSortControl`
(toad/qt/channel_sort.py) inherits it and renders through QToolButton + QMenu.

Pattern: the state owner lives here; each frontend attaches its own rendering.
Mirrors the `SidebarFilter` (PR #1972) and `PanelSpec` (PR #1984) hoists —
one authority per concept, two renderings.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from typing import Annotated, ClassVar

from agent_comms.messaging.display_order import (
    ChannelSort,
    DisplayOrder,
    NameChannelSort,
    ThreadSort,
)
from agent_comms.transport.request import ToolRequest
from agent_comms.transport.tools.sidebar import CommsSortChannelsTool
from toad.settings_schema import SETTINGS, ChannelListSettings

from formbridge.forms.declared_fields import Placeholder
from formbridge.utils.styling_utils import RESET_BUTTON_SYMBOL, RESET_BUTTON_TOOLTIP
from python_introspect import FieldLabel

from toad.client.application import ClientApplication
from toad.client.menu_entry import MenuEntry, MenuInlineAction
from toad.setting_declarations import FamilyChoices
from toad.sourced_state import ObjectSettingField, SourcedState


@dataclass(frozen=True)
class ThreadSortForm:
    """A thread list's sort form, for every frontend: its order's choices and placeholder."""

    choices: ClassVar[FamilyChoices] = FamilyChoices(ThreadSort)
    placeholder: ClassVar[Placeholder] = Placeholder("Mixed orders")
    order: Annotated[
        type[ThreadSort] | None, choices, FieldLabel("Member order"), placeholder
    ]


@dataclass(frozen=True)
class ChannelSortForm:
    """The channel list's sort form, for every frontend."""

    choices: ClassVar[FamilyChoices] = FamilyChoices(ChannelSort)
    placeholder: ClassVar[Placeholder] = Placeholder("Choose order")
    order: Annotated[
        type[ChannelSort] | None, choices, FieldLabel("Channel order"), placeholder
    ]


SortForm = ThreadSortForm | ChannelSortForm
SortFormType = type[ThreadSortForm] | type[ChannelSortForm]


class CommsSortWrite[Order: DisplayOrder]:
    """A sort control whose order the Core stores: each names the request its order is
    stored by, and the write goes through the observed Core. Textual's `CommsSortChoice`
    and Qt's `QtChannelListSort` both inherit it."""

    @abstractmethod
    def order_request(self, order: type[Order]) -> ToolRequest: ...

    async def write_order(self, observed, access, root, order: type[Order]) -> object:
        return await observed.write_order(access, root, self.order_request(order))


class SortControlBase[Order: DisplayOrder]:
    """State owner for an ordering choice; both frontends inherit and render.

    Holds the current `form` (the `ThreadSortForm`/`ChannelSortForm` the Textual
    form machinery instantiates per order), the `scope` text used in the tooltip,
    and the `form_type` constructor. `update_order` rebuilds the form when the
    order changes and calls the `sort_changed` hook so renderers repaint.

    `sort_label` and `sort_tooltip` are toolkit-neutral read helpers both
    renderings use directly.
    """

    def __init__(
        self,
        form_type: "SortFormType",
        scope: str,
        **kwargs,
    ) -> None:
        super().__init__(**kwargs)
        self.scope = scope
        self.form_type = form_type
        self.form: "SortForm | None" = None

    @property
    def order(self) -> "type[Order] | None":
        return self.form.order if self.form is not None else None

    def update_order(self, order: "type[Order] | None") -> None:
        """Rebuild the form when the chosen order changes; call `sort_changed`
        so the renderer repaints its label/tooltip."""
        if self.form is None or order is not self.order:
            self.form = self.form_type(order)
            self.sort_changed()

    def sort_menu_entries(self, choices, on_order) -> tuple:
        """The order choices followed by any declared settings menu items."""
        return (
            *(self.order_menu_entry(order, choices.label(order), on_order(order)) for order in choices.choices()),
            *self.settings_menu_items(),
        )

    def sort_changed(self) -> None:
        """Hook for renderers to repaint their display after `update_order`.
        Default is a no-op; subclasses override."""

    @property
    def sort_label(self) -> str:
        order = self.order
        text = (
            order.label() if order is not None
            else self.form.placeholder.text if self.form is not None
            else "Sort"
        )
        return f"{text} ▾"

    @property
    def sort_tooltip(self) -> str:
        order = self.order
        return (
            f"Sort {self.scope} by {order.label().lower()}" if order is not None
            else f"Choose how to sort {self.scope}"
        )

    def sort_app(self) -> ClientApplication:
        """The application owning settings and coordination; supplied by each frontend subclass."""
        raise NotImplementedError

    def schedule_settings_save(self, settings: object) -> None:
        """Persist updated settings asynchronously; supplied by each frontend subclass."""
        raise NotImplementedError

    def order_menu_entry(self, order: type[Order], label: str, run: Callable[[], object]) -> MenuEntry:
        """Menu row for one sort choice; scoped subclasses mark inherited/override visuals."""
        return MenuEntry(label=label, run=run)

    def select_order(self, order: type[Order]) -> None:
        """Write ``order`` through this control's frontend; subclasses override."""

    def settings_menu_items(self) -> list[MenuEntry]:
        """Settings items shown beside the order choices; empty unless a subclass adds them."""
        return []


class ChannelFilterToggles:
    """A channel menu's toggles and resets, derived from `ChannelListSettings`'s declared fields.
    The declaration is the roster — adding a boolean field to `ChannelListSettings` automatically
    adds a toggle here, with its label, scope source, and reset.  No hand-written list to update.

    Each frontend's sort control supplies `sort_app` (and `schedule_settings_save`), after
    this in the MRO, so neither is restated abstract here."""

    @abstractmethod
    def visibility_state_for(self, app: ClientApplication) -> SourcedState:
        """The settings state on ``app`` that this menu's toggles write."""

    def visibility_state(self) -> SourcedState:
        """The settings state the menu's toggles write."""
        return self.visibility_state_for(self.sort_app())

    def visibility_toggled(self) -> None:
        """A toggle was written to `visibility_state`."""

    def default_sort_order(self) -> type[DisplayOrder] | None:
        """Built-in default sort order for ``_reset_all`` when the order is not in ``ChannelListSettings``."""
        return None

    def _has_any_override(self) -> bool:
        state = self.visibility_state()
        if any(
            state.field_is_modified(state.field(f"sidebar.{name}"))
            for name in ChannelListSettings.__dataclass_fields__
        ):
            return True
        default_order = self.default_sort_order()
        return default_order is not None and self.order is not None and self.order is not default_order

    def settings_menu_items(self) -> list[MenuEntry]:
        """Every `ChannelListSettings` boolean toggle as one compact `MenuEntry`, plus
        a ``↺ Reset all`` row resetting both sort order and filters for this scope.

        Inherited/default values render visually muted (OpenHCS placeholder semantics) with
        provenance on hover tooltip; customized values stay bright with an inline ``↺``
        reset button on the same row instead of a separate per-field reset line."""
        state = self.visibility_state()
        items: list[MenuEntry] = []
        for name in ChannelListSettings.__dataclass_fields__:
            field = state.field(f"sidebar.{name}")
            if isinstance(field.value, bool):
                mark = "✓" if field.value else "○"
                modified = state.field_is_modified(field)
                inline_actions = (
                    (MenuInlineAction(
                        label=RESET_BUTTON_SYMBOL,
                        run=partial(self._reset_field, field),
                        tooltip=RESET_BUTTON_TOOLTIP,
                    ),)
                    if modified
                    else ()
                )
                items.append(
                    MenuEntry(
                        label=f"{mark} {field.label}",
                        run=partial(self._toggle_field, field),
                        inherited=not modified,
                        tooltip=field.source_text,
                        inline_actions=inline_actions,
                    )
                )
        items.append(
            MenuEntry(
                label=f"{RESET_BUTTON_SYMBOL} Reset all",
                run=self._reset_all,
                inherited=not self._has_any_override(),
                tooltip=state.reset_all_tooltip(),
            )
        )
        return items

    def _toggle_field(self, field: ObjectSettingField) -> None:
        field.edit(not field.value)
        self.visibility_toggled()

    def _reset_field(self, field: ObjectSettingField) -> None:
        field.reset()
        self.visibility_toggled()

    def _reset_all(self) -> None:
        state = self.visibility_state()
        for name in ChannelListSettings.__dataclass_fields__:
            field = state.field(f"sidebar.{name}")
            if field.allows_override:
                field.reset()
        default_order = self.default_sort_order()
        if default_order is not None and self.order is not default_order:
            self.select_order(default_order)
        self.visibility_toggled()


class ChannelListOrder(ChannelFilterToggles, CommsSortWrite[ChannelSort], SortControlBase[ChannelSort]):
    """The Channels panel header's order: the channel list's order, stored by
    `CommsSortChannelsTool`, with the stopped/archived/disconnected filters beside it in its menu.
    Textual's `ChannelListSort` and Qt's `QtChannelListSort` both inherit it."""

    def order_request(self, order: type[ChannelSort]) -> ToolRequest:
        return CommsSortChannelsTool(order=order)

    def default_sort_order(self) -> type[ChannelSort]:
        return NameChannelSort

    def order_menu_entry(self, order: type[ChannelSort], label: str, run: Callable[[], object]) -> MenuEntry:
        """Active global channel order carries default/custom cue + inline ``↺`` reset when customized."""
        if order is not self.order:
            return super().order_menu_entry(order, label, run)
        is_default = order is NameChannelSort
        inline_actions = (
            (MenuInlineAction(
                label=RESET_BUTTON_SYMBOL,
                run=partial(self.select_order, NameChannelSort),
                tooltip=RESET_BUTTON_TOOLTIP,
            ),)
            if not is_default
            else ()
        )
        return MenuEntry(
            label=f"✓ {label}",
            run=run,
            inherited=is_default,
            tooltip="Built-in default" if is_default else "Global setting",
            inline_actions=inline_actions,
        )

    def visibility_state_for(self, app: ClientApplication) -> SourcedState:
        """The global filters: every channel's, unless a channel holds its own."""
        return app.saved_settings.state

    def visibility_toggled(self) -> None:
        self.schedule_settings_save(self.sort_app().saved_settings)


class ChannelMemberOrder(ChannelFilterToggles, SortControlBase[ThreadSort]):
    """One channel's member order on the settings scope chain: Global → Project → Channel.
    Writing the sort edits this channel's settings field (which saves itself and re-lists the
    sidebar through `sidebar_filters`). Textual's `ChannelSortChoice` and Qt's
    `QtChannelSortControl` both inherit it."""

    scope: str

    def visibility_state_for(self, app: ClientApplication) -> SourcedState:
        return app.channel_settings(self.scope)

    def update_order(self, order: object) -> None:  # type: ignore[override]
        super().update_order(self.sort_app().channel_thread_sort(self.scope))

    def order_menu_entry(self, order: type[ThreadSort], label: str, run: Callable[[], object]) -> MenuEntry:
        """Active sort order carries inherited visual cue + inline ``↺`` reset when overridden."""
        state = self.visibility_state()
        field = state.field("sidebar.thread_sort")
        if order is not self.order:
            return super().order_menu_entry(order, label, run)
        is_inherited = state.is_field_inherited(field)
        inline_actions = (
            (MenuInlineAction(
                label=RESET_BUTTON_SYMBOL,
                run=partial(self._reset_field, field),
                tooltip=RESET_BUTTON_TOOLTIP,
            ),)
            if state.can_reset_override(field)
            else ()
        )
        return MenuEntry(
            label=f"✓ {label}",
            run=run,
            inherited=is_inherited,
            tooltip=field.source_text,
            inline_actions=inline_actions,
        )

    async def write_order(self, order: type[ThreadSort]) -> None:
        """Write the sort to this channel's settings field; `ScopeSettings` persists it and
        triggers `sidebar_filters` to re-list the sidebar."""
        SETTINGS.sidebar.thread_sort.bind(self.visibility_state()).edit(order)


class RelationshipOrder(SortControlBase["ThreadSort"]):
    """A thread's relationship groups' order: Textual's `RelationshipSort` and Qt's
    `QtRelationshipSort` both inherit it. The label shows the one order every sortable group
    shares (none when they differ), and a pick writes it to each group."""

    def update_groups(self, groups) -> None:
        orders = {group.order for group in groups}
        self.update_order(next(iter(orders)) if len(orders) == 1 else None)

    @staticmethod
    async def write_relationship_order(preparation, service, identity, groups, order) -> None:
        for group in groups:
            await preparation.run_thread(
                service.set_relationship_order, identity.thread_name(), type(group), order)
