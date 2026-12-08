"""The decisions a sidebar tree's lines make, owned once for both frontends.

A Qt line is a `QTreeWidgetItem` (or a widget over one) and a Textual line is a widget;
each draws, but what a line shows, what activating it does and what a group remembers are
declared here, and both frontends' lines inherit them.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import ClassVar

from toad.client.menu_entry import MenuEntry
from toad.client.relationship_row_menu import (
    AbsentRowOpenAction,
    HeldRowOpenAction,
    menu_entries_for_row,
)
from toad.client.theme_tones import TreeDisclosureTones
from toad.command_catalog import CommandCatalog
from ui_theme.scheme import ThemeColour


class DetailedLine:
    """A line of two rows: its title after its status prefix (the unread badge), then its
    own quieter detail indented under it. Textual's `DetailedRow` and Qt's `SidebarItem`
    draw it."""

    detail_indent: ClassVar[int] = 2
    """Cells the detail row is indented under the title."""

    @classmethod
    def detail_text(cls, detail: str) -> str:
        """The detail row as drawn: indented under the title."""
        return f"{' ' * cls.detail_indent}{detail}"

    @staticmethod
    def status_prefix(badge: str) -> str:
        """What precedes the title on the first row: the badge and one space, or nothing."""
        return f"{badge} " if badge else ""


class MemberGroupLine:
    """A line heading a group of rows: activating it opens or closes the members, and the
    group may then remember how the reader left it. Textual's `SidebarGroup` and Qt's
    `SidebarSection` inherit the decision; each says how its members show."""

    @property
    def members_open(self) -> bool:
        raise NotImplementedError

    def show_members(self, shown: bool) -> None:
        raise NotImplementedError

    def accepts_toggle(self) -> bool:
        """Whether the group can open or close now (Textual's while it holds members)."""
        return True

    def toggle_members(self) -> None:
        if self.accepts_toggle():
            self.show_members(not self.members_open)
            self.members_toggled()

    def members_toggled(self) -> None:
        """The reader opened or closed the group; a group that remembers it overrides this."""


class OpensCollapsed:
    """A target line that opens collapsed instead of expanding its children by default."""

    def opens_expanded(self) -> bool:
        return False


class StripHeadLine(OpensCollapsed, MemberGroupLine):
    """The line heading the bar beside a conversation's composer (a channel's, or a thread's):
    one compact row until opened, and activating it opens what it heads instead of reopening
    the tab already shown. Textual's `SelectedChannelHeaderRow` and Qt's `SelectedChannelLine`
    and `ThreadHeadLine`."""


class WelcomeSectionLine(MemberGroupLine):
    """A titled section of rows that are not the sidebar model's: it opens as the shared
    sidebar state says (`SidebarState.welcome_section_open`) and records what the reader
    leaves it as, so it stays put however often it is drawn again. Qt's `OpenSection` (the
    buses, under the sidebar's rows while it holds the window, and in the bus switcher)."""

    @property
    def section_title(self) -> str:
        raise NotImplementedError

    @property
    def sidebar_state(self):
        raise NotImplementedError

    def opens_expanded(self) -> bool:
        return self.sidebar_state.welcome_section_open(self.section_title)

    def members_toggled(self) -> None:
        self.sidebar_state.set_welcome_section_open(self.section_title, self.members_open)


class SidebarStatusLine(DetailedLine):
    """The sidebar's status: an observation status (`Connecting…`, `Behind`) or why the bus
    could not be read, its first line as the title and the rest as the detail under it.
    Textual's `SidebarStatus`, Qt's `StatusSection`, and the failed sidebar state's text all
    read it here."""

    key: ClassVar[str] = "__status__"

    @staticmethod
    def unavailable_text(error: BaseException) -> str:
        """What a sidebar says while the bus cannot be read: one persistent state,
        the same however many reopen attempts (connection.ObservationRetry) fail behind it."""
        return f"Comms unavailable; reconnecting\n{error}"

    @staticmethod
    def status_rows(text: str) -> tuple[str, str]:
        """The status as its title row and the detail under it."""
        title, _, detail = text.partition("\n")
        return title, detail


class TargetLine:
    """A line that opens a navigation target (a channel or a thread): it is keyed by the
    target's name and opens its members as the target says by default. Textual's
    `CommsRow` and Qt's `ConversationRow`.

    Its menu is declared here and nowhere else: `menu_entries` is what a right-click or a
    held finger offers in every frontend, and each toolkit only draws the entries
    (Textual's `ActionMenu.offer`, Qt's menu panel). A toolkit line that defined its own
    `menu_entries`, or built a menu by calling the owners below, fails
    `tests/model/test_menu_owners.py`."""

    target: object

    @property
    def target_name(self) -> str:
        return self.target.name

    def opens_expanded(self) -> bool:
        return self.target.expanded_by_default

    @property
    def menu_tree(self) -> LineMenuTree:
        """The tree the line is drawn in, which supplies the context its commands run in."""
        raise NotImplementedError

    async def menu_entries(self) -> tuple[MenuEntry, ...]:
        """The commands the line's target applies, in its tree's context."""
        return await CommandCatalog.pointer_menu(self.menu_tree.row_menu_context(self))


class LineMenuTree:
    """A tree of `TargetLine`s: the context a line's commands run in, and how a Comms
    relationship opens. Textual's sidebar trees and Qt's `ConversationRows` and
    `QtThreadCommsPanel` answer it."""

    def row_menu_context(self, line: TargetLine):
        """The command context for `line`'s target in this tree."""
        raise NotImplementedError

    def relationship_opener(self, line: RelationshipLine) -> Callable[[], object]:
        """What Open runs for a relationship line, captured when the menu opens."""
        raise NotImplementedError

    def copy_name(self, name: str) -> None:
        raise NotImplementedError

    def relationship_extra_entries(self, line: RelationshipLine) -> tuple[MenuEntry, ...]:
        """Optional relationship-specific actions appended to Open / Copy name."""
        del line
        return ()


class RelationshipLine(TargetLine):
    """A Comms relationship (Textual's `RelationshipRow`, Qt's `QtRelationshipItem`): its
    menu is Open while the relationship is available, Copy name, and any panel-owned actions
    such as toggling event-driven shadow watching."""

    available: bool

    async def menu_entries(self) -> tuple[MenuEntry, ...]:
        tree = self.menu_tree
        base = menu_entries_for_row(
            target_name=self.target_name,
            copy=tree.copy_name,
            open_callback=HeldRowOpenAction(tree.relationship_opener(self)) if self.available else AbsentRowOpenAction(),
        )
        return (*base, *tree.relationship_extra_entries(self))


class HeaderLine:
    """A group's header line: its title, elided into the room the other stretches leave;
    then its unread badge, which always shows, one cell after the title; then the group's
    control (a channel's member order). Textual's `GroupHeaderLine` and Qt's
    `HeaderLineControl`; a press on the title opens the line."""

    @staticmethod
    def badge_stretch(badge: str) -> str:
        return f" {badge}" if badge else ""

    @staticmethod
    def control_stretch(label: str) -> str:
        return f" {label}"


class TreeDisclosure:
    """Shared expand/collapse button declaration for both Textual (`Disclosure`) and Qt
    (`QtDisclosureTree` / `QtDisclosureDelegate`): larger triangles, a distinct button
    tone (`TreeDisclosureTones`), and a button width at least as wide as `RowTree.member_indent`
    so children never indent further in than their parent's collapse button."""

    disclosure_expanded: ClassVar[str] = "▼"
    disclosure_collapsed: ClassVar[str] = "▶"
    disclosure_cells: ClassVar[int] = 3
    disclosure_surface_tone: ClassVar[type[ThemeColour]] = TreeDisclosureTones.surface_tone
    disclosure_hover_tone: ClassVar[type[ThemeColour]] = TreeDisclosureTones.hover_tone
    disclosure_ink_colour: ClassVar[type[ThemeColour]] = TreeDisclosureTones.ink_colour

    @classmethod
    def disclosure_glyph(cls, expanded: bool) -> str:
        return cls.disclosure_expanded if expanded else cls.disclosure_collapsed

    @classmethod
    def disclosure_label(cls, expanded: bool) -> str:
        """The centered button face for monospace renderers (`` ▼ `` / `` ▶ ``)."""
        return cls.disclosure_glyph(expanded).center(cls.disclosure_cells)


class RowTree(TreeDisclosure):
    """A sidebar's tree of lines: members indent under their group's collapse button
    (never further in than it), and its scrollbar is one cell wide so a narrow sidebar
    keeps its text. Textual's `TargetTree` and Qt's `QtDisclosureTree` / `ConversationRows`."""

    member_indent: ClassVar[int] = 2
    scrollbar_cells: ClassVar[int] = 1


class FittedRowTree(RowTree):
    """A `RowTree` sized to its visible rows up to `most_rows` before scrolling (e.g.
    `QtSidebarBuses` and `ChannelActivitySidebar`)."""

    most_rows: ClassVar[int] = 6


class BusChoiceLine:
    """A bus a listing offers (a held bus, or a tailnet peer to ask): the line names it as
    the choice does, and choosing it does what the choice says. Textual's `BusOption` and
    Qt's `BusRow`."""

    choice: object

    def choose(self, host) -> None:
        self.choice.chosen(host)

