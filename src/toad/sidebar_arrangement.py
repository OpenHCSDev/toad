from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from operator import attrgetter
from typing import ClassVar, Protocol

from metaclass_registry import AbstractHooksMeta
from metaclass_registry.declared_family import DeclaredFamily
from toad.geometry import Region, Size, Spacing
from toad.client.sidebar_panels import PanelSpec
from toad.sidebar_placement import (
    ActiveSidebarPlacement,
    BandSplit,
    ChannelsSidebarPlacement,
    SidebarEdge,
    SidebarFold,
    SidebarGeometry,
    SidebarPlacement,
)
from toad.terminal_origin import TerminalLayout, TerminalOrigin


class ArrangementStore(Protocol):
    """Where a terminal's saved sidebar arrangement lives. The one Toad setting owns it on
    the desktop (SavedSettings over toad.json); a frontend that keeps no settings file holds
    the arrangement for its own session. SidebarLayout reads and writes only through this, so
    the move and float policy is the one owner over whichever store a frontend brings."""

    def current_terminals(self) -> tuple[TerminalLayout, ...]:
        """Every terminal origin's saved arrangement."""

    def store_terminals(self, terminals: tuple[TerminalLayout, ...]) -> None:
        """Replace the saved arrangements; the store decides whether and when to persist."""


class SidebarShift(DeclaredFamily, affix="SidebarShift"):
    available = True

    @abstractmethod
    def apply(self, layout: SidebarLayout, identity: type[SidebarPlacement], direction: type[SidebarEdge]) -> bool: ...

    @abstractmethod
    def tooltip(self, direction: type[SidebarEdge]) -> str: ...


class BlockedSidebarShift(SidebarShift):
    available = False

    def apply(self, layout: SidebarLayout, identity: type[SidebarPlacement], direction: type[SidebarEdge]) -> bool:
        return False

    def tooltip(self, direction: type[SidebarEdge]) -> str:
        return "Outside workspace edge"


class SwapSidebarShift(SidebarShift):
    def apply(self, layout: SidebarLayout, identity: type[SidebarPlacement], direction: type[SidebarEdge]) -> bool:
        return layout.swap(identity)

    def tooltip(self, direction: type[SidebarEdge]) -> str:
        return f"Swap with the sidebar toward {direction.declared_name}"


class MoveSidebarShift(SidebarShift):
    def apply(self, layout: SidebarLayout, identity: type[SidebarPlacement], direction: type[SidebarEdge]) -> bool:
        return layout.move(identity, direction)

    def tooltip(self, direction: type[SidebarEdge]) -> str:
        return f"Move sidebar to {direction.declared_name}"


class StoredSidebarLayout(metaclass=AbstractHooksMeta):
    """A frontend object holding its ``SidebarLayout`` directly in ``_layout``."""

    _layout: SidebarLayout

    @property
    def sidebar_layout(self) -> SidebarLayout:
        return self._layout


@dataclass(frozen=True, slots=True)
class PlacedSidebar:
    """Where the chrome arrangement last put one sidebar, in cells, and whether it was folded
    there: comparing two of these says whether the bar just opened or folded."""

    region: Region
    folded: bool


CHANNELS_PANEL = PanelSpec(title="Channels", flex=True)
"""The Channels sidebar's one panel: the channel groups with their threads nested under
each. Textual's ChannelsSidebar and Qt's channels surface both declare exactly this."""


class SidebarPresentation:
    """The current viewport's presentation, independent of saved fold and placement intent."""

    def folded(self, identity: type[SidebarPlacement], collapsed: bool) -> bool:
        return collapsed

    def resizable(self, identity: type[SidebarPlacement]) -> bool:
        return True

    def budget(self, axis: type[SidebarEdge], total: int, handles: int, expanded: int) -> int:
        return max(total - axis.conversation_minimum,
                   min(total, handles + axis.minimum * expanded))

    def extent(self, axis: type[SidebarEdge], total: int, handles: int, requested: int) -> int:
        return requested

    def clearance(self, axis: type[SidebarEdge], count: int, extent: int) -> int:
        return extent


@dataclass(frozen=True)
class DrawerSidebarPresentation(SidebarPresentation):
    """An axis that cannot fit its panes shows one drawer over the conversation.

    These sets are the current geometry's projection, never saved fold changes.
    Each cramped axis keeps its foreground pane and the other panes' strips.
    """

    axes: frozenset[type[SidebarEdge]]
    roles: frozenset[type[SidebarPlacement]]
    folded_roles: frozenset[type[SidebarPlacement]]

    def folded(self, identity: type[SidebarPlacement], collapsed: bool) -> bool:
        return collapsed or identity in self.folded_roles

    def resizable(self, identity: type[SidebarPlacement]) -> bool:
        return identity not in self.roles

    def budget(self, axis: type[SidebarEdge], total: int, handles: int, expanded: int) -> int:
        return total if axis in self.axes else super().budget(axis, total, handles, expanded)

    def extent(self, axis: type[SidebarEdge], total: int, handles: int, requested: int) -> int:
        return axis.drawer_extent(total, handles, requested) if axis in self.axes else requested

    def clearance(self, axis: type[SidebarEdge], count: int, extent: int) -> int:
        return axis.collapsed_extent * count if axis in self.axes else extent


@dataclass(frozen=True, slots=True)
class ResolvedSidebarLayout:
    bars: dict[type[SidebarPlacement], Region]
    gutter: Spacing


class SidebarLayout:
    """Placement policy over the arrangement saved for this terminal origin.

    The settings own the placements: each role's saved record, or the role's
    own initial placement until the user moves or resizes it.

    Owns per-identity collapsed state too: each SidebarPlacement is either
    collapsed (bar visible, pane hidden) or open (bar visible, pane expanded).
    Frontends read `is_collapsed` / write `set_collapsed` / `toggle_collapsed`
    through this one owner — no parallel ``_pane_open`` dict on Qt or
    ``SideBar.collapsed`` reactive on Textual answering the same question twice.
    Default is collapsed (True) until something opens the pane; a pane that is
    not currently available (e.g. the thread settings on the welcome tab) is
    always treated collapsed regardless of its stored state.
    """

    minimum_percent = 15
    maximum_percent = 50
    sole_role: ClassVar[type[SidebarPlacement]] = ChannelsSidebarPlacement
    """The bar that takes the whole window while no tab is shown: the comms sidebar (its
    channels, threads, search and buses), with Toad's banner at its head. It replaced the
    welcome page (Tristan, 2026-11-18): opening a row gives the first tab, and the bar
    returns to its kept placement beside it, with the other bars the view brings."""
    # A grip or the slider held below this folds the pane when released.
    fold_percent = minimum_percent // 2

    def __init__(self, settings: ArrangementStore, origin: type[TerminalOrigin],
                 alone: Callable[[], bool] = lambda: False) -> None:
        self.settings, self.origin = settings, origin
        # Whether no tab is shown: the application answers it from the selected view (the
        # welcome mode is the one view that is not a tab), so nothing here keeps a copy.
        self._alone = alone
        self._collapsed: dict[type[SidebarPlacement], bool] = {}
        self._foreground = self.sole_role
        self.presentation: SidebarPresentation = SidebarPresentation()
        # Extents a grip is holding: the bars are drawn at them, but nothing is written to the
        # settings until the hold ends (`keep_held`), so a drag costs only its layout.
        self._held: dict[type[SidebarPlacement], int] = {}

    @property
    def alone(self) -> bool:
        """No tab is shown: the `sole_role` bar holds the window."""
        return self._alone()

    def holds_alone(self, identity: type[SidebarPlacement]) -> bool:
        """Whether ``identity``'s bar takes the whole window: no tab is shown and it is the
        `sole_role`. Such a bar is open whatever its kept fold, and shows no strip, grip or
        placement controls: there is nothing beside it to make room for."""
        return identity is self.sole_role and self.alone

    def kept_collapsed(self, identity: type[SidebarPlacement]) -> bool:
        """The fold kept for ``identity``: True (only its toggle) until something opens it.
        `set_collapsed` and `toggle_collapsed` read and write this one, never the open state a
        bar holding the window alone shows over it."""
        return self._collapsed.get(identity, True)

    def is_collapsed(self, identity: type[SidebarPlacement]) -> bool:
        """Whether the bar for ``identity`` shows only its toggle (True) or its
        expanded pane too (False): its kept fold, except that a bar holding the window
        alone is open; its kept fold returns with the first tab."""
        return not self.holds_alone(identity) and self.kept_collapsed(identity)

    def activate(self, identity: type[SidebarPlacement]) -> None:
        """The pane the reader last operated; compact presentation gives it the drawer."""
        self._foreground = identity

    def shown_collapsed(self, identity: type[SidebarPlacement], collapsed: bool) -> bool:
        return not self.holds_alone(identity) and self.presentation.folded(identity, collapsed)

    def set_collapsed(self, identity: type[SidebarPlacement], value: bool) -> bool:
        """Keep ``identity``'s fold; returns whether what the bar shows changed."""
        shown = self.is_collapsed(identity)
        self._collapsed[identity] = value
        return self.is_collapsed(identity) != shown

    def toggle_collapsed(self, identity: type[SidebarPlacement]) -> bool:
        """Flip ``identity``'s kept fold; returns the new value."""
        new_value = not self.kept_collapsed(identity)
        self._collapsed[identity] = new_value
        return new_value

    def collapsed_map(self) -> dict[type[SidebarPlacement], bool]:
        """Every placement's collapsed state in one dict, as `resolve` reads it. A role
        the layout has never seen is collapsed (its default). Includes every active role,
        so pack/share logic can iterate the whole set in one pass."""
        return {role: self.is_collapsed(role) for role in self.placements}

    @property
    def terminal(self) -> TerminalLayout:
        """This origin's saved arrangement, or an empty one until something is saved."""
        saved = (terminal for terminal in self.settings.current_terminals()
                 if terminal.origin is self.origin)
        return next(saved, TerminalLayout(self.origin))

    @property
    def resting_placements(self) -> dict[type[SidebarPlacement], SidebarPlacement]:
        """The kept arrangement: the settings' placements, or each role's initial one."""
        saved = {type(placement): placement for placement in self.terminal.placements}
        return {role: saved.get(role, role.initial()) for role in ActiveSidebarPlacement.members_with(ActiveSidebarPlacement)}

    @property
    def placements(self) -> dict[type[SidebarPlacement], SidebarPlacement]:
        """The arrangement as drawn now: the kept one, with any extent a grip is holding."""
        placements = self.resting_placements
        for role, percent in self._held.items():
            placements[role] = replace(placements[role], extent_percent=percent)
        return placements

    @property
    def holding(self) -> bool:
        return bool(self._held)

    def hold(self, identity: type[SidebarPlacement], percentage: int) -> bool:
        """A grip holds ``identity``'s slot at ``percentage``: drawn so, not yet kept."""
        placements = self.placements
        percentage = max(self.minimum_percent, min(self.maximum_percent, percentage))
        slot = self._slot(placements, identity)
        if all(placements[key].extent_percent == percentage for key in slot):
            return False
        for key in slot:
            self._held[key] = percentage
        return True

    def keep_held(self) -> bool:
        """The hold ended: write the held extents to the settings once."""
        if not self._held:
            return False
        placements = self.placements
        self._held.clear()
        self._store(placements)
        return True

    def drop_held(self) -> None:
        """The hold ended without keeping what it held (the pane folded instead)."""
        self._held.clear()

    def split(self, side: type[SidebarEdge]) -> int:
        """The first bar's share of the band on this edge."""
        saved = {split.side: split for split in self.terminal.splits}
        return saved.get(side, BandSplit(side)).percent

    def set_split(self, side: type[SidebarEdge], percent: int) -> bool:
        percent = max(0, min(100, percent))
        if self.split(side) == percent:
            return False
        others = tuple(split for split in self.terminal.splits if split.side is not side)
        self._save(replace(self.terminal, splits=(*others, BandSplit(side, percent))))
        return True

    def splits_before(self, identity: type[SidebarPlacement],
                      collapsed: Mapping[type[SidebarPlacement], bool]) -> bool:
        """Whether an earlier shown bar in this one's band sits beside it on the left."""
        shown = tuple(key for key in self._slot(self.placements, identity) if key in collapsed)
        return shown.index(identity) > 0

    def splits_after(self, identity: type[SidebarPlacement],
                     collapsed: Mapping[type[SidebarPlacement], bool]) -> bool:
        """Whether the next shown bar in this one's band sits beside it, so its splitter shows:
        every pair of shown bars in a horizontal band sits side by side (both open, both folded,
        or one open beside a narrow folded strip)."""
        shown = tuple(key for key in self._slot(self.placements, identity) if key in collapsed)
        index = shown.index(identity)
        return index + 1 < len(shown)

    def toggle_face(self, identity: type[SidebarPlacement],
                    collapsed: Mapping[type[SidebarPlacement], bool]) -> type[SidebarEdge]:
        """The shape this bar's toggle takes: a column while it is folded beside an open bar in
        its band, otherwise its own edge's strip. The band's most open fold names its room,
        as `HeightSidebarEdge.pack` reads it."""
        shown = tuple(key for key in self._slot(self.placements, identity) if key in collapsed)
        room = max((SidebarFold.of(collapsed[key]) for key in shown), key=attrgetter("shares")).band
        return SidebarFold.of(collapsed[identity]).face(room, self.get(identity).side)

    def next_in_band_folded(self, identity: type[SidebarPlacement],
                            collapsed: Mapping[type[SidebarPlacement], bool]) -> bool:
        """Whether the next shown bar in this band is folded (and therefore draws its own
        full-height leading hairline beside this open pane)."""
        shown = tuple(key for key in self._slot(self.placements, identity) if key in collapsed)
        index = shown.index(identity)
        return index + 1 < len(shown) and collapsed[shown[index + 1]]

    def _store(self, placements: dict[type[SidebarPlacement], SidebarPlacement]) -> None:
        self._save(replace(self.terminal, placements=tuple(placements.values())))

    def _save(self, terminal: TerminalLayout) -> None:
        others = tuple(saved for saved in self.settings.current_terminals()
                       if saved.origin is not self.origin)
        self.settings.store_terminals((*others, terminal))

    def get(self, identity: type[SidebarPlacement]) -> SidebarPlacement:
        return self.placements[identity]

    def move(self, identity: type[SidebarPlacement], side: type[SidebarEdge]) -> bool:
        placements = self.placements
        current = placements[identity]
        if current.side is side:
            return False
        peers = [key for key, placement in placements.items()
                 if key != identity and placement.side is side]
        placements[identity] = replace(current, side=side, order=len(peers))
        self._renumber(placements, current.side)
        # Joining bars that share its room adopts one extent: the largest among them.
        slot = self._slot(placements, identity)
        extent = max(placements[key].extent_percent for key in slot)
        for key in slot:
            placements[key] = replace(placements[key], extent_percent=extent)
        self._store(placements)
        return True

    def swap(self, identity: type[SidebarPlacement]) -> bool:
        placements = self.placements
        current = placements[identity]
        peers = [key for key, placement in placements.items()
                 if key != identity and placement.side is current.side]
        if not peers:
            return False
        other = peers[0]
        placements[identity] = replace(current, order=placements[other].order)
        placements[other] = replace(placements[other], order=current.order)
        self._store(placements)
        return True

    def directions(self, identity: type[SidebarPlacement]) -> dict[type[SidebarEdge], SidebarShift]:
        """Each spatial arrow swaps the neighbour that lies that way, stops at the bar's own
        wall, or moves the bar to that edge. Where a neighbour lies is its edge's `onward`:
        inward for left and right columns, rightward along a top or bottom band."""
        placements = self.placements
        current = placements[identity]
        onward = current.side.onward()
        steps = {onward: 1, onward.opposite(): -1}
        orders = {peer.order for key, peer in placements.items()
                  if key != identity and peer.side is current.side}
        actions: dict[type[SidebarEdge], SidebarShift] = {}
        for direction in SidebarEdge.members_with(SidebarEdge):
            if direction in steps and current.order + steps[direction] in orders:
                actions[direction] = SwapSidebarShift()
            elif direction is current.side:
                actions[direction] = BlockedSidebarShift()
            else:
                actions[direction] = MoveSidebarShift()
        return actions

    def shift(self, identity: type[SidebarPlacement], direction: type[SidebarEdge]) -> bool:
        return self.directions(identity)[direction].apply(self, identity, direction)

    def resize(self, identity: type[SidebarPlacement], percentage: int) -> bool:
        placements = self.placements
        percentage = max(self.minimum_percent, min(self.maximum_percent, percentage))
        resized = self._slot(placements, identity)
        if all(placements[key].extent_percent == percentage for key in resized):
            return False
        for key in resized:
            placements[key] = replace(placements[key], extent_percent=percentage)
        self._store(placements)
        return True

    def float_mode(self, identity: type[SidebarPlacement]) -> bool:
        placements = self.placements
        current = placements[identity]
        placements[identity] = replace(current, floating=not current.floating)
        self._store(placements)
        return placements[identity].floating

    def viewport_presentation(self, viewport: Size,
                              collapsed: dict[type[SidebarPlacement], bool],
                              placements: Mapping[type[SidebarPlacement], SidebarPlacement]) -> SidebarPresentation:
        """Choose presentation from admitted panes and each axis's existing room contract."""
        cramped: set[type[SidebarEdge]] = set()
        drawer_roles: set[type[SidebarPlacement]] = set()
        folded_roles: set[type[SidebarPlacement]] = set()
        groups: dict[type[SidebarEdge], list[type[SidebarPlacement]]] = {}
        for identity, placement in placements.items():
            if identity in collapsed:
                groups.setdefault(placement.side.axis(), []).append(identity)
        for axis, roles in groups.items():
            open_roles = [identity for identity in roles if not collapsed[identity]]
            slots = [slot for side in SidebarEdge.members_with(axis)
                     for slot in side.slots([identity for identity in roles
                                             if placements[identity].side is side])]
            if open_roles and not axis.has_room(viewport, slots, collapsed):
                cramped.add(axis)
                drawer_roles.update(roles)
                foreground = self._foreground if self._foreground in open_roles else open_roles[0]
                folded_roles.update(identity for identity in roles if identity is not foreground)
        if cramped:
            return DrawerSidebarPresentation(frozenset(cramped), frozenset(drawer_roles),
                                             frozenset(folded_roles))
        return SidebarPresentation()

    def resolve(self, viewport: Size, collapsed: dict[type[SidebarPlacement], bool], *,
                resting: bool = False) -> ResolvedSidebarLayout:
        """Pack each axis once; top/bottom surfaces own the corners.

        Float changes only conversation clearance. A pushed inner peer clears
        its floating outer peer too; collapsed handles always reserve space.
        """
        placements = self.resting_placements if resting else self.placements
        presentation = self.viewport_presentation(viewport, collapsed, placements)
        if not resting:
            self.presentation = presentation
        collapsed = {identity: presentation.folded(identity, value)
                     for identity, value in collapsed.items()}
        spans: dict[type[SidebarPlacement], SidebarGeometry] = {}
        occupied = gutter = Spacing()
        edges = SidebarEdge.members_with(SidebarEdge)
        for axis in dict.fromkeys(edge.axis() for edge in edges):
            total = max(0, axis.extent(viewport))
            sides = {
                side: sorted((key for key, placement in placements.items()
                              if key in collapsed and placement.side is side),
                             key=lambda key: placements[key].order)
                for side in SidebarEdge.members_with(axis)
            }
            slots = [slot for side, keys in sides.items() for slot in side.slots(keys)]
            folded = {slot: all(collapsed[key] for key in slot) for slot in slots}
            extents = {
                slot: axis.collapsed_extent if folded[slot] else max(
                    max(axis.minimum, total * placements[key].extent_percent // 100)
                    for key in slot if not collapsed[key])
                for slot in slots
            }
            handles = sum(extent for slot, extent in extents.items() if folded[slot])
            extents = {slot: extent if folded[slot] else presentation.extent(axis, total, handles, extent)
                       for slot, extent in extents.items()}
            # Rounding goes in the placements' fixed order, so a swap keeps every extent.
            rank = {key: index for index, key in enumerate(placements)}
            expanded = sorted((slot for slot in extents if not folded[slot]),
                              key=lambda slot: min(rank[key] for key in slot))
            budget = presentation.budget(axis, total, handles, len(expanded))
            wanted = sum(extents[slot] for slot in expanded)
            available = max(0, budget - handles)
            if wanted > available:
                minimum = min(axis.minimum, available // len(expanded))
                surplus = available - minimum * len(expanded)
                demand = wanted - minimum * len(expanded)
                for slot in expanded:
                    extents[slot] = minimum + surplus * (extents[slot] - minimum) // demand
                for slot in expanded[:available - sum(extents[slot] for slot in expanded)]:
                    extents[slot] += 1
            if handles > total:
                for slot in extents:
                    extents[slot] = total * extents[slot] // handles
            for side, keys in sides.items():
                sized = {key: axis.collapsed_extent if collapsed[key] and not folded[slot] else extents[slot]
                         for slot in side.slots(keys) for key in slot}
                packed = dict(zip(keys, side.pack([sized[key] for key in keys],
                                                  [SidebarFold.of(collapsed[key]) for key in keys],
                                                  viewport, self.split(side))))
                spans.update(packed)
                reach = {key: span.offset + span.extent for key, span in packed.items()}
                occupied += side.gutter(max(reach.values(), default=0))
                clearance = max((reach[key] for key in keys
                                 if collapsed[key] or not placements[key].floating), default=0)
                gutter += side.gutter(presentation.clearance(axis, len(side.slots(keys)), clearance))
        return ResolvedSidebarLayout(
            {key: placements[key].side.region(viewport, span, occupied) for key, span in spans.items()},
            gutter,
        )

    @staticmethod
    def _slot(placements: dict[type[SidebarPlacement], SidebarPlacement],
              identity: type[SidebarPlacement]) -> tuple[type[SidebarPlacement], ...]:
        """The bars sharing identity's room on its edge, identity included."""
        side = placements[identity].side
        keys = sorted((key for key, placement in placements.items() if placement.side is side),
                      key=lambda key: placements[key].order)
        slot, = (slot for slot in side.slots(keys) if identity in slot)
        return slot

    @staticmethod
    def _renumber(placements: dict[type[SidebarPlacement], SidebarPlacement],
                  side: type[SidebarEdge]) -> None:
        names = sorted((key for key, placement in placements.items()
                        if placement.side is side), key=lambda key: placements[key].order)
        for index, key in enumerate(names):
            placements[key] = replace(placements[key], order=index)

    def ordered(self) -> tuple[type[SidebarPlacement], ...]:
        edges = SidebarEdge.members_with(SidebarEdge)
        placements = self.placements
        return tuple(sorted(placements, key=lambda key:
                            (edges.index(placements[key].side),
                             placements[key].side.order_key(placements[key].order))))
