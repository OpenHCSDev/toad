"""Toolkit-neutral sidebar panel metadata.

`PanelSpec` carries the identity + layout fields both frontends need to describe
a panel: `title` (which doubles as the key under which `SidebarState.panels_collapsed`
stores the panel's collapsed state), `flex` (whether the panel keeps room to
grow into on open), the default `collapsed` state used at first mount, and a
stable `id` for CSS/testing selectors. None of these fields carry widget
references, so the spec imports from either frontend. Each frontend subclasses
this and attaches its own widget reference — Textual's `SideBar.Panel` adds
`widget`/`header_control`, Qt's analog holds a `QWidget`.

Keeping the identity fields in one place means both frontends address the same
panel by the same key when they read/write `SidebarState.panels_collapsed` via
its `is_panel_collapsed` / `set_panel_collapsed` accessors — one authority for
whether a panel is open, so the two frontends can never disagree about its state.
"""

from __future__ import annotations

from abc import abstractmethod
from typing import ClassVar

from metaclass_registry import AbstractHooksMeta
from metaclass_registry.mro_dispatch import handles
from toad.client.panel_spec import PanelSpec
from ui_theme.scheme import ForegroundColour, SidebarToneColour, ThemeColour

from toad.client.menu_entry import MenuEntry, MenuRowDisplay
from toad.client.session_tracker import SidebarState
from toad.client.subscribers import CoreObserverDispatch
from toad.core.events import CoordinationObserved, OpenTabsChanged
from toad.thread_actions import ThreadAction


class SettingsPanelMeta:
    """Identity and layout spec of the Settings sidebar page, declared once so deferred
    Qt sidebar builders do not import ``agent_settings`` or ``formbridge`` at startup."""

    panel_spec: ClassVar[PanelSpec] = PanelSpec(title="Settings", flex=True, id="settings")
    panel_identity: ClassVar[object] = "settings"


class SidebarPanelPage[Entry]:
    """A retained sidebar panel page owned by a `PanelMenuModel`."""

    panel_entry: Entry

    def init_panel_page(self, entry: Entry) -> None:
        self.panel_entry = entry


class PanelEntries[Entry]:
    """The declared panel behind a frontend's entry."""

    def entry_panel(self, entry: Entry) -> PanelSpec:
        return entry  # type: ignore[return-value]


class PanelMenuModel[Entry, Page: SidebarPanelPage](PanelEntries[Entry]):
    """A sidebar whose panels are shown one at a time, picked from a list: Textual's
    `PanelMenu` and Qt's `QtPanelMenu` both inherit this. The entries come from the viewed
    object in its order; the pick opens on the entry the sidebar's `SidebarState` last
    remembered, else the first, and each pick is remembered there."""

    entries: tuple[Entry, ...]
    navigation: SidebarState
    pages: dict

    def page(self, key: Entry) -> Page:
        """This key's page, built the first time it is shown and never when it is only listed."""
        if key not in self.pages:
            self.pages[key] = self.realize_page(key)
        return self.pages[key]

    @abstractmethod
    def realize_page(self, entry: Entry) -> Page:
        """Build this entry's page: its header controls over its panel."""

    @abstractmethod
    def entry_identity(self, entry: Entry) -> object:
        """What names this entry across lazy realizations of its panel."""

    def configuration_entry(self, panel: PanelSpec) -> Entry:
        """Find the existing destination declared for the viewed object's forms."""
        return next(entry for entry in self.entries if self.entry_panel(entry).id == panel.id)

    def initial_entry(self) -> Entry:
        remembered = self.navigation.panel_identity
        return next((entry for entry in self.entries if self.entry_identity(entry) == remembered),
                    self.entries[0])

    def remember_entry(self, entry: Entry) -> None:
        self.navigation.panel_identity = self.entry_identity(entry)


class SidebarPanelCollapse(metaclass=AbstractHooksMeta):
    """A collapsible sidebar panel's open state and surface colours: Textual's
    `SideBarCollapsible` and Qt's `QtSidebarPanelFrame` both inherit this, so both frontends
    read and write the one record and inherit the same surface/ink roles."""

    panel_surface_colour: ClassVar[type[ThemeColour]] = SidebarToneColour
    panel_foreground_colour: ClassVar[type[ThemeColour]] = ForegroundColour

    @property
    @abstractmethod
    def panel_title(self) -> str: ...

    @property
    @abstractmethod
    def panel_state(self) -> SidebarState: ...

    def stored_collapsed(self, default: bool) -> bool:
        return self.panel_state.is_panel_collapsed(self.panel_title, default)

    def record_collapsed(self, collapsed: bool) -> None:
        self.panel_state.set_panel_collapsed(self.panel_title, collapsed)


class SidebarPanelColumn[Entry](PanelEntries[Entry], metaclass=AbstractHooksMeta):
    """A sidebar's scrolling column of collapsible panels: Textual's `SidebarViewport` and
    Qt's `QtSidebarPanels` both inherit this. Each entry becomes one collapsible framing its
    panel, opened as the sidebar's `SidebarState` last left it (else as the panel declares);
    an open flex panel takes the column's spare room."""

    @abstractmethod
    def panel_frame(self, entry: Entry, collapsed: bool):
        """This frontend's collapsible around the entry's panel, opened or not."""

    def panel_frames(self, entries, navigation: SidebarState) -> tuple:
        frames = []
        for entry in entries:
            panel = self.entry_panel(entry)
            frames.append(self.panel_frame(entry, navigation.is_panel_collapsed(panel.title, panel.collapsed)))
        return tuple(frames)

    @staticmethod
    def claims_room(panel: PanelSpec, collapsed: bool) -> bool:
        return panel.flex and not collapsed


class ActionPropertiesPanel:
    """One Core configuration form embedded in Comms on both frontends.

    Its original declaration supplies the editor; Apply uses the original guarded writer.
    """

    context: object
    definition: object

    @property
    def panel_identity(self) -> object:
        return self.definition.declaration

    async def handle_submission(self, arguments) -> None:
        await ThreadAction.submit(self.context, self.definition, arguments)

    async def refresh_configuration(self, context, definition, fields) -> None:
        """A clean form follows its declaration; a draft keeps its captured writer."""
        if await self.refresh_draft(definition, context.title, fields, context.observed.core):
            self.context = context

    def dismiss_control(self) -> None:
        super().dismiss_control()
        self.request_configuration_refresh()

    def preparation_completed(self) -> None:
        super().preparation_completed()
        self.request_configuration_refresh()

    @abstractmethod
    def request_configuration_refresh(self) -> None:
        """The native pane reads Core again after discarding this draft."""


class ViewActionsPanel(CoreObserverDispatch, MenuRowDisplay):
    """The viewed object's right-click options as a settings-pane entry: Textual's
    `ViewActions` and Qt's `QtViewActions` both inherit this and render the exact
    menu the workspace also supplies to the viewed tab."""

    panel_spec: ClassVar[PanelSpec] = PanelSpec(title="Actions", flex=True, id="view-actions")
    panel_identity: ClassVar[object] = "view-actions"

    def observe_actions(self, view) -> None:
        """Follow both saved thread changes and local workspace changes."""
        self.observe_core(view.app.coordination_access.events)
        self.observe_core(view.app.events)

    @handles(CoordinationObserved, OpenTabsChanged)
    def actions_changed(self, event: CoordinationObserved | OpenTabsChanged) -> None:
        self.refresh_actions()

    @abstractmethod
    def refresh_actions(self) -> None:
        """Re-read the viewed object's menu inside the native frontend."""
        raise NotImplementedError

    async def menu_entries_for(self, view) -> tuple[MenuEntry, ...]:
        """Bind the settings-bar entry to the same viewed tab as its context menu."""
        return await view.app.workspace_sessions.menu_entries(view.configuration_mode)
