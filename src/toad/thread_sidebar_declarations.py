"""Toolkit-neutral family of the panels the thread sidebar shows. Both Textual's
`SessionPanel` family (`widgets/session_thread_panels.py`) and Qt's `ThreadSettingsPane`
(`qt/placement.py`) derive their roster directly from `ThreadSidebarPanel`, so a new panel
added here appears on both frontends automatically — no hand-rolled tuple, no string keys.

Each frontend renders a panel through a class inheriting `ThreadSidebarPanelBody`, naming
its `panel_type` class directly. Qt composes every member of `ThreadSidebarPanel` from its
bodies and fails loud on a member with none.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Iterable
from typing import ClassVar

from metaclass_registry import AbstractHooksMeta

from metaclass_registry.declared_family import DeclaredFamily
from toad.client.panel_spec import PanelSpec


class ThreadSidebarPanel(DeclaredFamily, affix="SidebarPanel"):
    """One thread-sidebar panel's toolkit-neutral identity. Declaration order is display order."""

    heading: ClassVar[str]
    panel_id: ClassVar[str | None] = None
    collapsed: ClassVar[bool] = False
    flex: ClassVar[bool] = False
    deferred_qt_module: ClassVar[str | None] = None

    @classmethod
    def qt_panel_module(cls) -> str:
        """Deferred Qt panel module name (`toad.qt.<name>`), derived from the declaration."""
        return cls.deferred_qt_module or f"{cls.declared_name}_panel"

    @classmethod
    def panel_spec(cls) -> PanelSpec:
        """The collapsible panel both sidebars frame this entry in: its heading keys the
        sidebar's shared `SidebarState`, as Textual's `SessionPanel.compose_panel` keys it."""
        return PanelSpec(
            title=cls.heading,
            flex=cls.flex,
            collapsed=cls.collapsed,
            id=cls.panel_id or f"{cls.declared_name}-panel",
        )


class DmSidebarPanel(ThreadSidebarPanel, declared_name=None):
    """Panels shown in DM / conversation views as well as session views."""


class ChannelSidebarPanel(ThreadSidebarPanel, declared_name=None):
    """Panels whose subject is a named channel rather than a thread."""


class CommsSidebarPanel(DmSidebarPanel, ChannelSidebarPanel):
    """The thread's comms: its head says which bus, which thread and what runs it
    (`toad.client.coordination_panel`), then the thread's relationships."""

    heading = "Comms"
    deferred_qt_module = "thread_comms_panel"


class PlanSidebarPanel(ThreadSidebarPanel):
    heading = "Plan"
    collapsed = True


class ProjectSidebarPanel(ThreadSidebarPanel):
    heading = "Project"
    collapsed = True
    flex = True


class ChangesSidebarPanel(DmSidebarPanel):
    """Live git status, changed files, unified diff, and commit/push/PR actions."""

    heading = "Changes"
    collapsed = True
    flex = True


class TerminalSidebarPanel(DmSidebarPanel):
    deferred_qt_module = "terminal_surface"
    """Embedded interactive PTY shell anchored to the viewed thread's checkout."""

    heading = "Terminal"
    collapsed = True
    flex = True


class TasksSidebarPanel(DmSidebarPanel):
    """Original active and completed tasks, with borrowed read-only output."""

    heading = "Tasks"
    collapsed = True
    flex = True


class ContextSidebarPanel(ThreadSidebarPanel):
    heading = "Context"


class BindsConversationView:
    """A sidebar pane or panel that rebinds to the active conversation view."""

    def bind(self, view) -> None:
        """Follow ``view``."""
        raise NotImplementedError


class ThreadSidebarPanelBody(BindsConversationView):
    """One thread-sidebar panel as a frontend renders it: Textual's `SessionPanel` family and
    each Qt panel widget inherit this. The class names its `ThreadSidebarPanel` member by
    `panel_type`, and that member owns the heading, id, collapsed and flex defaults both read."""

    panel_type: ClassVar[type[ThreadSidebarPanel]]

    def __init_subclass__(cls, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        if "panel_type" in vars(cls):
            panel_type = cls.panel_type
            if panel_type not in ThreadSidebarPanel.members_with(ThreadSidebarPanel):
                raise TypeError(f"{cls.__qualname__}.panel_type must be a concrete ThreadSidebarPanel member, got {panel_type!r}")

    @classmethod
    def panel_spec(cls) -> PanelSpec:
        return cls.panel_type.panel_spec()

    def sidebar_controls(self) -> tuple[object, ...]:
        """Header controls shown beside this panel's title; most panels have none."""
        return ()

    def present(self) -> None:
        """Refresh this panel's visible contents when the sidebar presents."""

    def _paint_theme(self) -> None:
        """Apply the active theme stylesheet to this sidebar panel."""

    def retire(self) -> None:
        """Stop live animations or timers owned by this panel before window teardown."""


class ThreadSidebarContents[Entry](metaclass=AbstractHooksMeta):
    """What the thread sidebar lists, in order: the roster's panels, the viewed object's
    right-click actions (`ViewActionsPanel`), its one Settings page (`SettingsPanel`: the
    settings tree and Core's agent settings at each scope of the view's chain), then the
    settings its agent session advertised. Textual's `ThreadSidebar` and Qt's
    `ThreadSettingsPane` both inherit this, so both list the same entries after the same
    roster."""

    @abstractmethod
    def roster_entries(self) -> Iterable[Entry]:
        """The roster's panels, as this frontend draws them."""

    @abstractmethod
    def view_action_entries(self, view) -> Iterable[Entry]:
        """The viewed object's right-click actions panel, as this frontend draws it."""

    @abstractmethod
    def settings_entry(self, view) -> Entry:
        """The viewed object's Settings page, as this frontend draws it."""

    @abstractmethod
    def session_settings_entry(self, view) -> Entry:
        """The settings ``view``'s agent session advertised (`SessionSettingsPanel`), as this
        frontend draws them. Listed only for a view whose sources present an agent session."""

    def thread_entries(self, view) -> tuple[Entry, ...]:
        return (
            *self.roster_entries(),
            *self.view_action_entries(view),
            *view.view_settings_entries(self),
            *view.session_settings_entries(self),
        )
