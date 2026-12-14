"""Qt sort controls for the Channels sidebar: the panel header's channel order and each
channel's member order.

Both inherit `SortControlBase` (the current form, label and tooltip) and `CommsSortWrite`
(the request each order is stored by, written through the observed Core) — the same two
owners Textual's `ChannelListSort` and `ChannelSortChoice` inherit — so the two frontends
label and write an order identically. The panel header uses `QtSortButton` (a single
`QToolButton`), while per-channel rows in `ConversationRows` use lightweight non-widget
`QtChannelSortControl` instances painted directly into cached row images with zero child
widgets inside the tree viewport.
"""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtWidgets import QWidget
from agent_comms.messaging.display_order import ChannelSort, DisplayOrder, ThreadSort
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from toad.client.application import ClientApplication
from toad.client.line_blocks import MutedRole
from toad.client.menu_entry import MenuEntry
from toad.client.sort_control import ChannelListOrder, ChannelMemberOrder, ChannelSortForm, SortControlBase, ThreadSortForm

from toad.qt.menu import QtMenu
from toad.qt.metrics import UiGap
from toad.qt.tap_flash import QtTextButton


class QtSortMenu[Order: DisplayOrder](SortControlBase[Order]):
    """Shared Qt pop-up menu and write dispatch for sort controls, without requiring each
    control to own a `QWidget`."""

    _form_type: type
    _host: QWidget

    def choice_entries(self) -> tuple[MenuEntry, ...]:
        """The orders, then the settings fields introspected from the declaration."""
        choices = self._form_type.choices
        orders = tuple(
            self.order_menu_entry(order, choices.label(order), partial(self._picked, order))
            for order in choices.choices()
        )
        toggles = tuple(self.settings_menu_items())
        return orders + toggles

    def _menu_anchor(self) -> QRect:
        return QtMenu.anchor_of(self._host)

    def open_choices(self, *, anchor: QRect | None = None) -> None:
        QtMenu.of(self._host).show_entries(
            self.choice_entries(),
            self._menu_anchor() if anchor is None else anchor,
        )

    def schedule_settings_save(self, settings) -> None:
        asyncio.ensure_future(settings.save())

    def select_order(self, order: type[Order]) -> None:
        self._picked(order)

    def _picked(self, order: type[Order]) -> None:
        if order is not self.order:
            asyncio.ensure_future(self.write_picked(order))

    @abstractmethod
    async def write_picked(self, order: type[Order]) -> None:
        """Store the picked order where its owner keeps it."""


class QtSortButton[Order: DisplayOrder](QtSortMenu[Order], QtTextButton, metaclass=PyQtWidgetMeta):
    """A sort choice as a one-line button whose tap lists its form's orders, then any
    settings it toggles, in the window's pop-up menu under the button; a pick hands the
    order to `write_picked`, and only the observation that follows repaints the label."""

    def __init__(self, form_type, scope: str, parent: QWidget | None = None) -> None:
        super().__init__(form_type=form_type, scope=scope, parent=parent)
        self._form_type = form_type
        self._host = self
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setAutoRaise(True)
        # The label already ends in the shared "▾".
        self.setStyleSheet("QToolButton { padding: 0px; border: none; }")
        self._sync_compact_height()
        self.clicked.connect(self._on_clicked)
        self.sort_changed()

    def _sync_compact_height(self) -> None:
        self.setMinimumHeight(self.fontMetrics().lineSpacing() + 2 * UiGap.normal)

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._sync_compact_height()

    def _on_clicked(self, _checked: bool = False) -> None:
        self.open_choices()

    def sort_changed(self) -> None:
        self.setText(self.sort_label)
        self.setToolTip(self.sort_tooltip)


class QtAppSortMenu[Order: DisplayOrder](QtSortMenu[Order]):
    """A Qt sort menu bound to `ClientApplication` (`sort_app` declared once for both the
    panel-header button and per-channel painted controls)."""

    _app: ClientApplication

    def sort_app(self):
        return self._app


class QtSortControl[Order: DisplayOrder](QtAppSortMenu[Order], QtSortButton[Order]):
    """A channel sort choice button whose plate keeps the label legible over a long line's text."""

    def __init__(self, app: ClientApplication, form_type, scope: str, parent: QWidget | None = None) -> None:
        self._app = app
        super().__init__(form_type, scope, parent)
        app.renderer.themed(self, lambda: self.apply_text_style(app.renderer, MutedRole.colour))


class QtChannelListSort(ChannelListOrder, QtSortControl[ChannelSort]):
    """The Channels panel header's channel order, as Textual's `ChannelListSort`."""

    def __init__(self, app: ClientApplication, parent: QWidget | None = None) -> None:
        super().__init__(app, ChannelSortForm, "channels", parent)

    async def write_picked(self, order: type[ChannelSort]) -> None:
        access = self._app.coordination_access
        observed = await access.preparation.run_thread(access.observation.observed)
        await self.write_order(observed, access, str(observed.root), order)


class QtChannelSortControl(ChannelMemberOrder, QtAppSortMenu[ThreadSort]):
    """One channel's member order, as Textual's `ChannelSortChoice` — lightweight non-widget
    owner painted directly by `QtNameWaveDelegate` so scrolling the sidebar tree pays zero
    child-widget paint events."""

    def __init__(
        self,
        app: ClientApplication,
        channel_name: str,
        host: QWidget,
        *,
        on_changed: Callable[[], None] | None = None,
        anchor_provider: Callable[[], QRect] | None = None,
    ) -> None:
        self._app = app
        self._form_type = ThreadSortForm
        self._host = host
        self._on_changed = on_changed
        self._anchor_provider = anchor_provider
        super().__init__(form_type=ThreadSortForm, scope=channel_name)

    def _menu_anchor(self) -> QRect:
        if self._anchor_provider is not None:
            return self._anchor_provider()
        return super()._menu_anchor()

    def sort_changed(self) -> None:
        if self._on_changed is not None:
            self._on_changed()

    async def write_picked(self, order: type[ThreadSort]) -> None:
        await self.write_order(order)
