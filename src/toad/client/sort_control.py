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
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, ClassVar

from agent_comms.display_order import ChannelSort, ThreadSort
from formbridge.forms.declared_fields import Placeholder
from python_introspect import FieldLabel

from toad.preferences import SETTINGS
from toad.setting_declarations import FamilyChoices

if TYPE_CHECKING:
    from agent_comms.display_order import DisplayOrder
    from formbridge.forms.declared_fields import FieldPath
    from agent_comms.transport.request import ToolRequest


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


class CommsSortWrite[Order: "DisplayOrder"]:
    """A sort control whose order the Core stores: each names the request its order is
    stored by, and the write goes through the observed Core. Textual's `CommsSortChoice`
    and Qt's `QtSortControl` both inherit it."""

    @abstractmethod
    def order_request(self, order: "type[Order]") -> "ToolRequest": ...

    async def write_order(self, observed, access, root, order: "type[Order]") -> object:
        return await observed.write_order(access, root, self.order_request(order))


class SortControlBase[Order: "DisplayOrder"]:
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

    def visibility_fields(self) -> "tuple[FieldPath, ...]":
        """Settings the menu toggles beside the orders."""
        return ()


class ChannelFilterToggles:
    """A channel menu's toggles and sort, derived from `ChannelListSettings`'s declared fields.
    The declaration is the roster — adding a boolean field to `ChannelListSettings` automatically
    adds a toggle here, with its label, scope source, and reset.  No hand-written list to update.

    Each frontend's sort control supplies `sort_app` (and `schedule_settings_save`), after
    this in the MRO, so neither is restated abstract here."""

    @abstractmethod
    def visibility_state(self):
        """The settings state the menu's toggles write."""

    def visibility_toggled(self) -> None:
        """A toggle was written to `visibility_state`."""

    def settings_menu_items(self) -> "list[tuple[Callable[[], None], str]]":
        """Every `ChannelListSettings` field as a menu item, introspected from the declaration.
        Booleans become toggles; each shows its scope source and reset when overridden."""
        state = self.visibility_state()
        from toad.preferences import ChannelListSettings
        from toad.sourced_state import SourcedState
        items: list[tuple[Callable[[], None], str]] = []
        for name in ChannelListSettings.__dataclass_fields__:
            path = SETTINGS.sidebar.path(name)
            field = path.bind(state)
            if isinstance(field.value, bool):
                mark = '✓' if field.value else '○'
                source = ""
                if isinstance(state, SourcedState):
                    source = f" ({state.source_text(path.path)})"
                items.append((partial(self._toggle_field, path), f"{mark} {field.label}{source}"))
                if isinstance(state, SourcedState) and state.parameters[path.path] is not None:
                    items.append((partial(self._reset_field, path), f"↩ Reset {field.label}"))
        return items

    def _toggle_field(self, path: "FieldPath") -> None:
        field = path.bind(self.visibility_state())
        field.edit(not field.value)
        self.visibility_toggled()

    def _reset_field(self, path: "FieldPath") -> None:
        state = self.visibility_state()
        from toad.sourced_state import SourcedState
        if isinstance(state, SourcedState) and state.parameters[path.path] is not None:
            state.parameters[path.path] = None
            self.visibility_toggled()


class ChannelListOrder(ChannelFilterToggles, CommsSortWrite["ChannelSort"]):
    """The Channels panel header's order: the channel list's order, stored by
    `CommsSortChannelsTool`, with the stopped/archived filters beside it in its menu.
    Textual's `ChannelListSort` and Qt's `QtChannelListSort` both inherit it."""

    def order_request(self, order: "type[ChannelSort]") -> "ToolRequest":
        from agent_comms.transport.tools.sidebar import CommsSortChannelsTool
        return CommsSortChannelsTool(order=order)

    def visibility_state(self):
        """The global filters: every channel's, unless a channel holds its own."""
        return self.sort_app().saved_settings.state

    def visibility_toggled(self) -> None:
        self.schedule_settings_save(self.sort_app().saved_settings)


class ChannelMemberOrder(ChannelFilterToggles, CommsSortWrite["ThreadSort"]):
    """One channel's member order on the settings scope chain: Global → Project → Channel.
    Writing the sort edits this channel's settings field and saves; the sidebar re-lists
    from the effect. Textual's `ChannelSortChoice` and Qt's `QtChannelSortControl` both
    inherit it."""

    scope: str

    def visibility_state(self):
        return self.sort_app().channel_settings(self.scope)

    def order_request(self, order: "type[ThreadSort]") -> "ToolRequest":
        from agent_comms.transport.tools.sidebar import CommsSortChannelTool
        return CommsSortChannelTool(name=self.scope, order=order)

    def resolved_order(self, observation_order: "type[ThreadSort] | None") -> "type[ThreadSort] | None":
        """The sort order for this channel: settings if set, else the observation's."""
        settings_order = SETTINGS.sidebar.thread_sort.bind(self.visibility_state()).value
        return settings_order if settings_order is not None else observation_order

    async def write_order(self, observed, access, root, order: "type[ThreadSort]") -> None:
        """Write the sort to this channel's settings field instead of the bus tool.
        The scope chain resolves it; the sidebar_reorder effect re-lists."""
        state = self.visibility_state()
        SETTINGS.sidebar.thread_sort.bind(state).edit(order)
        self.schedule_settings_save(self.sort_app().saved_settings)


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
