"""Qt sort controls for the Channels sidebar: the panel header's channel order and each
channel's member order.

Both inherit `SortControlBase` (the current form, label and tooltip) and `CommsSortWrite`
(the request each order is stored by, written through the observed Core) — the same two
owners Textual's `ChannelListSort` and `ChannelSortChoice` inherit — so the two frontends
label and write an order identically. This module adds only the QToolButton; its choices
open in the window's one pop-up menu (`QtMenu`).
"""

from __future__ import annotations

import asyncio
from abc import abstractmethod
from functools import partial
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QWidget
from pyqt_reactive.protocols.widget_adapters import PyQtWidgetMeta

from agent_comms.display_order import ChannelSort, DisplayOrder, ThreadSort
from toad.client.line_blocks import MutedRole
from toad.client.menu_entry import MenuEntry
from toad.client.sort_control import ChannelListOrder, ChannelMemberOrder, ChannelSortForm, CommsSortWrite, SortControlBase, ThreadSortForm

from toad.qt.menu import QtMenu
from toad.qt.tap_flash import QtTextButton

if TYPE_CHECKING:
    from toad.qt.window import QtToadApp


class QtSortButton[Order: DisplayOrder](SortControlBase[Order], QtTextButton, metaclass=PyQtWidgetMeta):
    """A sort choice as a one-line button whose tap lists its form's orders, then any
    settings it toggles, in the window's pop-up menu under the button; a pick hands the
    order to `write_picked`, and only the observation that follows repaints the label."""

    def __init__(self, form_type, scope: str, parent: QWidget | None = None) -> None:
        super().__init__(form_type=form_type, scope=scope, parent=parent)
        self.setWindowFlags(Qt.WindowType.Widget)
        self.setAutoRaise(True)
        # The label already ends in the shared "▾".
        self.setStyleSheet("QToolButton { padding: 0px; border: none; }")
        # One text line tall, as Textual's one-row segment.
        self.setFixedHeight(self.fontMetrics().lineSpacing())
        self._form_type = form_type
        self.clicked.connect(self.open_choices)
        self.sort_changed()

    def choice_entries(self) -> tuple[MenuEntry, ...]:
        """The orders, then the settings this choice toggles, each with its current mark."""
        choices = self._form_type.choices
        orders = tuple(MenuEntry(label=choices.label(order), run=partial(self._picked, order))
                       for order in choices.choices())
        toggles: list[MenuEntry] = []
        for path in self.visibility_fields():
            toggles.append(MenuEntry(
                label=self.visibility_toggle_label(path),
                run=partial(self._toggle_visibility, path)))
            if self._can_reset_visibility(path):
                toggles.append(MenuEntry(
                    label=f"↩ Reset {path.bind(self.visibility_state()).label}",
                    run=partial(self._reset_visibility, path)))
        return orders + tuple(toggles)

    def open_choices(self) -> None:
        QtMenu.of(self).show_entries(self.choice_entries(), QtMenu.anchor_of(self))

    def schedule_settings_save(self, settings) -> None:
        asyncio.ensure_future(settings.save())

    def sort_changed(self) -> None:
        self.setText(self.sort_label)
        self.setToolTip(self.sort_tooltip)

    def _picked(self, order: type[Order]) -> None:
        if order is not self.order:
            asyncio.ensure_future(self.write_picked(order))

    @abstractmethod
    async def write_picked(self, order: type[Order]) -> None:
        """Store the picked order where its owner keeps it."""


class QtSortControl[Order: DisplayOrder](CommsSortWrite[Order], QtSortButton[Order]):
    """A channel sort choice: written through the Core that supplies the observed rows
    (`CommsSortWrite`). Its plate keeps the label legible over a long line's text."""

    def __init__(self, app: QtToadApp, form_type, scope: str, parent: QWidget | None = None) -> None:
        self._app = app
        super().__init__(form_type, scope, parent)
        app.renderer.themed(self, lambda: self.apply_text_style(app.renderer, MutedRole.colour))

    def sort_app(self):
        return self._app

    async def write_picked(self, order: type[Order]) -> None:
        access = self._app.coordination_access
        observed = await access.preparation.run_thread(access.observation.observed)
        await self.write_order(observed, access, str(observed.root), order)


class QtChannelListSort(ChannelListOrder, QtSortControl[ChannelSort]):
    """The Channels panel header's channel order, as Textual's `ChannelListSort`."""

    def __init__(self, app: QtToadApp, parent: QWidget | None = None) -> None:
        super().__init__(app, ChannelSortForm, "channels", parent)


class QtChannelSortControl(ChannelMemberOrder, QtSortControl[ThreadSort]):
    """One channel's member order, as Textual's `ChannelSortChoice`."""

    def __init__(self, app: QtToadApp, channel_name: str, parent: QWidget | None = None) -> None:
        super().__init__(app, ThreadSortForm, channel_name, parent)
