"""Toolkit-neutral sidebar observation states and state machine shared by Textual and Qt.

`SidebarModelState` (and its members `Detached`, `FailedSidebarState`, `BoundSidebar`,
`Current`, `Behind`) and `SidebarStateMachine` drive observation binding, change dispatch,
and status presentation through abstract toolkit hooks, with zero UI imports.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType

from agent_comms.messaging.display_references import ReferenceContext
from agent_comms.ui_model.changes import Changes
from agent_comms.ui_model.sidebar import ChannelRowModel, SidebarModel

from toad.client.sidebar_filter import ChannelMemberTimesSource
from toad.client.channel_scope import ChannelProjection
from toad.client.connection import FailedObservation, Observing
from toad.client.row_age_refresh import RowAgeRefresh
from toad.client.sidebar_lines import SidebarStatusLine
from toad.client.subscribers import SidebarSubscriber
from toad.sidebar_changes import (
    AllSidebarRows,
    ChangedChannels,
    ChangedThreads,
    SidebarChange,
)
from toad.sidebar_rows import RowAge

EMPTY = SidebarModel(lambda callback: None)


class SidebarModelState(ABC):
    def shows_child(self, view: SidebarStateMachine, child) -> bool:
        """Whether this state's sidebar displays this direct child (Textual visibility hook).

        Default: hide every child. Backends with their own visibility story (Qt) ignore this.
        """
        return False

    def root(self):
        raise RuntimeError("The sidebar has no observed service.")

    @property
    def shown(self) -> SidebarModel:
        return EMPTY

    def current_model(self) -> SidebarModel | None:
        return None

    def displayed_model(self) -> SidebarModel | None:
        return self.retained_model()

    def fit_panel_visibility(self, panel) -> None:
        pass

    def sync_member_group(self, group, changed: frozenset[str]) -> None:
        pass

    def serves(self, path) -> bool:
        return False

    def retained_root(self):
        """Last observed bus root kept across a transient outage, or None."""
        return None

    def retained_model(self) -> SidebarModel | None:
        """Last shown SidebarModel kept across a transient outage, or None."""
        return None

    def observes(self, observed: Observing) -> bool:
        return False

    def unsubscribe(self, view: SidebarStateMachine) -> None:
        pass

    def changes(self, changes):
        return changes

    def apply(self, view: SidebarStateMachine, changes) -> None:
        pass

    def current_for(self, view: SidebarStateMachine, *, has_changes: bool = False) -> SidebarModelState:
        return self

    def shows_rows(self, view: SidebarStateMachine) -> bool:
        return view.accepts_observation()

    def present(self, view: SidebarStateMachine) -> None:
        view.hide_status()
        view.coordination_access().update_sidebar_interest()


class Detached(SidebarModelState):
    """No opened service or model belongs to this view."""

    def shows_rows(self, view: SidebarStateMachine) -> bool:
        return False


@dataclass(frozen=True)
class FailedSidebarState(SidebarModelState):
    observed: FailedObservation
    retained_root_path: object = None
    retained_sidebar: SidebarModel | None = None

    def serves(self, path) -> bool:
        return self.retained_root_path is not None and self.retained_root_path == path

    def retained_root(self):
        return self.retained_root_path

    def retained_model(self) -> SidebarModel | None:
        return self.retained_sidebar

    def shows_child(self, view: SidebarStateMachine, child) -> bool:
        return child is view.unavailable

    def present(self, view: SidebarStateMachine) -> None:
        view.show_status(SidebarStatusLine.unavailable_text(self.observed.error))
        view.coordination_access().update_sidebar_interest()


@dataclass(frozen=True)
class BoundSidebar(SidebarModelState):
    observed: Observing

    def shows_child(self, view: SidebarStateMachine, child) -> bool:
        return (child is view.unavailable) == self.observed.sidebar.observation.shows_status()

    def root(self):
        return self.observed.root

    def serves(self, path) -> bool:
        return self.observed.root == path

    def retained_root(self):
        return self.observed.root

    def retained_model(self) -> SidebarModel | None:
        return self.observed.sidebar

    def observes(self, observed: Observing) -> bool:
        return self.observed is observed

    def unsubscribe(self, view: SidebarStateMachine) -> None:
        self.observed.sidebar.channels.unsubscribe(view.channels_changed)
        self.observed.sidebar.threads.unsubscribe(view.threads_changed)

    def current_for(self, view: SidebarStateMachine, *, has_changes: bool = False) -> SidebarModelState:
        if not view.accepts_observation():
            return self.hidden_state(has_changes=has_changes)
        return self.present_current()

    def hidden_state(self, *, has_changes: bool) -> BoundSidebar:
        return Behind(self.observed)

    def present(self, view: SidebarStateMachine) -> None:
        observation = self.observed.sidebar.observation
        if observation.shows_status():
            view.show_status(observation.status_text())
        else:
            view.hide_status()
        view.coordination_access().update_sidebar_interest()

    def present_current(self) -> Current:
        return Current(self.observed)


class Current(BoundSidebar):
    def present_current(self) -> Current:
        return self

    def hidden_state(self, *, has_changes: bool) -> BoundSidebar:
        return Behind(self.observed) if has_changes else HiddenCurrent(self.observed)

    def current_model(self) -> SidebarModel:
        return self.observed.sidebar

    def displayed_model(self) -> SidebarModel:
        return self.observed.sidebar

    def fit_panel_visibility(self, panel) -> None:
        if panel.parentWidget() is not None:
            panel.setVisible(panel.topLevelItemCount() > 0)

    def sync_member_group(self, group, changed: frozenset[str]) -> None:
        group.reconcile_keys(group.member_keys, changed=changed)

    def apply(self, view: SidebarStateMachine, changes) -> None:
        if changes:
            view.sync(**changes)

    @property
    def shown(self) -> SidebarModel:
        return self.observed.sidebar


class HiddenCurrent(BoundSidebar):
    """Bound and already up to date with the model while hidden; reopening without
    intervening model changes restores `Current` without forcing a full tree rebuild."""

    def hidden_state(self, *, has_changes: bool) -> BoundSidebar:
        return Behind(self.observed) if has_changes else self


class Behind(BoundSidebar):
    def changes(self, changes):
        return dict(change=AllSidebarRows(), reorder=True)


class SidebarStateMachine(ChannelProjection, ChannelMemberTimesSource, RowAgeRefresh, SidebarSubscriber[Observing, FailedObservation]):
    """The toolkit-neutral state transitions and change-dispatch of a sidebar view.

    A backend mixes this in alongside its toolkit's widget/subscription base; the state's
    `present` drives the view through `show_status`/`hide_status`/`coordination_access` so
    the transitions stay shared. Qt and Textual both inherit this instead of restating the
    bind/present/apply chain.
    """

    model_state: SidebarModelState = Detached()
    """The current observation state. Textual overrides this as a `reactive`."""
    _presented_member_times: Mapping[str, Mapping[str, float]] = MappingProxyType({})

    @abstractmethod
    def accepts_observation(self) -> bool:
        """Whether this view shows the model now."""

    def shown_channels(self, model: SidebarModel) -> Mapping[str, ChannelRowModel]:
        """The channel rows this tree draws, in model order: every listed one, unless it is
        scoped to one channel."""
        return model.listed_channels()

    @abstractmethod
    def sync(self, *, change: SidebarChange, reorder: bool = False) -> None:
        """Apply the model's declared row change."""

    @abstractmethod
    def show_status(self, text: str) -> None:
        """Render a status/unavailable message in this view's own label widget."""

    @abstractmethod
    def hide_status(self) -> None:
        """Hide the status/unavailable label this view owns."""

    @abstractmethod
    def coordination_access(self):
        """The CoordinationAccess facade the state machine talks to."""

    def shows_sidebar(self) -> bool:
        return self.model_state.shows_rows(self)

    @property
    def navigation_root(self):
        return self.model_state.root()

    @property
    def references(self) -> ReferenceContext:
        return self.model_state.shown.observation.require_snapshot().references

    def model_replaced(self) -> None:
        """Retire what showed the previous service's rows."""

    def unsubscribe(self) -> None:
        previous = self.model_state
        self.model_state = Detached()
        self._presented_member_times = MappingProxyType({})
        previous.unsubscribe(self)

    def stop_showing(self) -> None:
        self.stop_row_ages()
        self.coordination_access().leave_sidebar(self)
        self.unsubscribe()

    def bind_failed_observation(self, observed: FailedObservation) -> None:
        previous = self.model_state
        retained_root = previous.retained_root()
        retained_model = previous.retained_model()
        self.unsubscribe()
        self.model_state = FailedSidebarState(
            observed,
            retained_root_path=retained_root,
            retained_sidebar=retained_model,
        )
        if retained_model is None:
            self.model_replaced()
        self.present()

    def bind_observation(self, observed: Observing) -> None:
        if self.model_state.observes(observed):
            return
        same_root = self.model_state.serves(observed.root)
        self.unsubscribe()
        self.model_state = Behind(observed)
        observed.sidebar.channels.subscribe(self.channels_changed)
        observed.sidebar.threads.subscribe(self.threads_changed)
        if not same_root:
            self.model_replaced()
        self.present()

    def channels_changed(self, changes: Changes[str]) -> None:
        self.present(
            change=ChangedChannels(frozenset((*changes.added, *changes.changed))),
            reorder=bool(changes.added or changes.removed or changes.order is not None),
        )

    def threads_changed(self, changes: Changes[str]) -> None:
        self.present(
            change=ChangedThreads(
                frozenset((*changes.added, *changes.removed, *changes.changed))
            )
        )

    def row_ages_visible(self) -> bool:
        return self.accepts_observation()

    def channel_member_times(self, model: SidebarModel, channel: ChannelRowModel) -> Mapping[str, float]:
        return channel.member_since

    def _channels_with_changed_member_times(self, model: SidebarModel) -> frozenset[str]:
        previous = self._presented_member_times
        return frozenset(
            name
            for name, channel in self.shown_channels(model).items()
            if previous.get(name) != self.channel_member_times(model, channel)
        )

    def record_channel_member_times(
        self, model: SidebarModel, channels: Mapping[str, ChannelRowModel]
    ) -> None:
        updated = dict(self._presented_member_times)
        for name, channel in channels.items():
            updated[name] = self.channel_member_times(model, channel)
        self._presented_member_times = updated

    def row_ages(self) -> Iterable[RowAge]:
        model = self.model_state.current_model()
        if model is None:
            return ()
        return (RowAge.of(stamp) for channel in self.shown_channels(model).values()
                for stamp in self.channel_member_times(model, channel).values())

    def paint_row_ages(self) -> None:
        model = self.model_state.current_model()
        if model is not None:
            self.sync(change=ChangedThreads(frozenset(model.threads.rows)))

    def present(self, **changes) -> None:
        """Publish the next state before it applies pending model changes."""
        previous = self.model_state
        if not changes:
            retained = previous.retained_model()
            if retained is not None:
                moved = self._channels_with_changed_member_times(retained)
                if moved:
                    changes = {"change": ChangedChannels(moved)}
        self.model_state = previous.current_for(self, has_changes=bool(changes))
        self.model_state.present(self)
        applied = previous.changes(changes)
        self.model_state.apply(self, applied)
        shown = self.model_state.current_model()
        if shown is not None:
            change = applied.get("change")
            if change is None:
                self.record_channel_member_times(shown, self.shown_channels(shown))
            else:
                change.record_member_times(self, shown)
        self.schedule_row_ages()
