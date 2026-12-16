"""Native views of Core's declaration-owned team groups and tables."""

from __future__ import annotations

import time

from agent_comms.coordination.errors import DeferredRead, ReadAgain
from agent_comms.errors import RelationViolationError, RouteChangedError
from agent_comms.projects.work_branches import WorkBranchError
from agent_comms.registry.thread_identity import ThreadIncarnation
from agent_comms.task_attachments.disclosure_text import (
    AccentTone,
    DisclosureEntry,
    DisclosureKey,
    DisclosureText,
    ErrorTone,
    HudTone,
    MutedTone,
    RecordKey,
    SuccessTone,
    ViewTable,
    WarningTone,
)
from agent_comms.task_attachments.team_pings import AlarmGroup, AlarmSection
from agent_comms.team.board_actions import BoardActionOffer
from agent_comms.team.team_hud import TeamHud
from agent_comms.team.team_hud_records import HudRecord, HudSection, Teammate
from agent_comms.transport.tools.team_reads import TeammateRead
from agent_comms.ui_model.hud_groups import HudGroup
from agent_comms.ui_model.observation import ReadOperation, UnreadableHistory
from agent_comms_hooks import ToolRefusedError
from metaclass_registry.mro_dispatch import MroDispatch, handles
from textual import on
from textual.app import ComposeResult
from textual.containers import HorizontalGroup, VerticalGroup
from textual.content import Content
from textual.css.native import NativeDeclaration, Variable
from textual.css.styles import Styles
from textual.events import Mount, Unmount
from textual.message import Message
from textual.style import Style
from textual.widgets import Collapsible, Input, Static
from ui_theme.scheme import (
    AccentColour,
    ErrorColour,
    MutedColour,
    SuccessColour,
    ThemeColour,
    WarningColour,
)

from toad.app_node import ToadNode
from toad.client.team_board import BoardCommand, TeamBoardState, TeamHudChanged, TeamMemberBoard
from toad.core.events import TeamHudFailed
from toad.core_event_carrier import CoreEventReceiver
from toad.widgets.keyed_rows import QueriedWidgetKeyedRows
from toad.native_style import (
    AutoHeight,
    AutoWidth,
    Bold,
    DockedBottom,
    FillWidth,
    NoMargin,
    SidePadding,
    StableVerticalScroll,
    StartsHidden,
)
from toad.screens.modal import CenteredScreen, DismissibleShadedScreen, ModalPanel
from toad.widgets.acting_button import ActingButton, DismissButton
from toad.widgets.checkbox import Checkbox
from toad.widgets.declared_disclosure import DeclaredDisclosure
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from rich.text import Text
from textual.events import Resize
from textual.widgets import DataTable
from textual.widgets._data_table import RowKey
from toad.widget_actions import OpensSelected
from toad.worker_group import WorkerGroup


class TeamDetailRead(WorkerGroup):
    """Reads the selected record's original; a newer selection supersedes one running."""

    exclusive = True


class UnitTone(MroDispatch):
    """Bind Core's shared tone tiers to native theme colours, not group semantics."""

    @classmethod
    def of(cls, tone: type[HudTone]) -> type[ThemeColour]:
        return cls.handler_for(tone)(tone)

    @handles(MutedTone)
    @staticmethod
    def ordinary(tone: type[MutedTone]) -> type[MutedColour]:
        return MutedColour

    @handles(WarningTone)
    @staticmethod
    def attention(tone: type[WarningTone]) -> type[ThemeColour]:
        return WarningColour

    @handles(AccentTone)
    @staticmethod
    def accent(tone: type[AccentTone]) -> type[ThemeColour]:
        return AccentColour

    @handles(SuccessTone)
    @staticmethod
    def success(tone: type[SuccessTone]) -> type[ThemeColour]:
        return SuccessColour

    @handles(ErrorTone)
    @staticmethod
    def error(tone: type[ErrorTone]) -> type[ThemeColour]:
        return ErrorColour


class HalfViewportMaxHeight:
    """Widget capped at half the viewport height."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.max_height = "50vh"


@dataclass(frozen=True)
class TableSelection[R](ABC):
    """Own empty/selected presentation dispatch, never transport or reader work."""

    @property
    def key(self) -> DisclosureKey:
        return DisclosureKey()

    @abstractmethod
    def present_to(self, view: TeamDetails) -> None: ...

    def place_cursor(self, table: TeamTable) -> None:
        """An empty selection has no native cursor to place."""

    @classmethod
    def from_records(cls, records: Mapping[DisclosureKey, R],
                     *preferred: DisclosureKey) -> TableSelection[R]:
        for key in preferred:
            if key in records:
                return SelectedTableRecord(key, records[key])
        for key, record in records.items():
            return SelectedTableRecord(key, record)
        return EmptyTableSelection()


@dataclass(frozen=True)
class EmptyTableSelection[R](TableSelection[R]):
    def present_to(self, view: TeamDetails) -> None:
        view.clear_selection()


@dataclass(frozen=True, slots=True)
class SelectedTableRecord[R](TableSelection[R]):
    key: DisclosureKey = field()
    record: R

    def present_to(self, view: TeamDetails) -> None:
        view.show_selection(self.key, self.record)

    def place_cursor(self, table: TeamTable) -> None:
        native = table.entity_keys[self.key]
        table.move_cursor(row=table.get_row_index(native), animate=False, scroll=False)


class TeamTable(HalfViewportMaxHeight, OpensSelected, DataTable[Text], AutoHeight):
    class Selected(Message):
        def __init__(self, selection: TableSelection[HudRecord]) -> None:
            self.selection = selection
            super().__init__()

    def __init__(self, source: ViewTable[HudRecord]) -> None:
        super().__init__(cursor_type="row", show_row_labels=False)
        self.records: dict[RowKey, SelectedTableRecord[HudRecord]] = {}
        self.entity_keys: dict[DisclosureKey, RowKey] = {}
        self.present(source)

    def present(self, source: ViewTable[HudRecord]) -> None:
        self.source = source
        self.call_after_refresh(self.reconcile_source)

    @property
    def selected(self) -> TableSelection[HudRecord]:
        if not self.row_count:
            return EmptyTableSelection()
        key = self.coordinate_to_cell_key(self.cursor_coordinate).row_key
        return self.records[key]

    def row_tone(self, record: HudRecord) -> type[ThemeColour]:
        return UnitTone.of(record.hud_group.tone)

    def preferred_selection(self) -> TableSelection[HudRecord]:
        """A focused cursor outranks the frame's selection, which trails it by two messages."""
        if self.has_focus and self.selected.key in self.source.entities:
            return self.selected
        return self.query_ancestor(TeamFrameView).selected

    def reconcile_source(self) -> None:
        """A table mounted for a moved record is the one focus was waiting for."""
        previous = self.selected
        offset = self.scroll_offset
        entities = self.source.entities
        selected = TableSelection[HudRecord].from_records(
            entities, self.preferred_selection().key, previous.key,
        )
        available = self.size.width - self.scrollbar_size_vertical
        layout = self.source.layout(available - self.cell_padding * 2 * len(self.source.columns))
        widths = layout.widths(max(1, available - self.cell_padding * 2 * len(layout.columns)))
        self.show_header = bool(layout.header_rows())
        rows = [tuple(Text(text, overflow="fold") for text in texts)
                for texts in layout.texts]
        columns_changed = tuple((column.key.value, column.width) for column in self.ordered_columns) != tuple(
            (column.name, width) for column, width in zip(layout.columns, widths)
        )
        same_rows = (tuple(self.entity_keys) == tuple(entities)
                     and tuple(row.key for row in self.ordered_rows) == tuple(self.entity_keys.values())
                     and tuple(tuple(self.get_row(key)) for key in self.entity_keys.values()) == tuple(rows))
        with self.prevent(DataTable.RowHighlighted):
            if same_rows and not columns_changed:
                self.records = {self.entity_keys[entity]: SelectedTableRecord(entity, record)
                                for entity, record in entities.items()}
            else:
                self.clear(columns=columns_changed)
                if columns_changed:
                    for column, width in zip(layout.columns, widths):
                        self.add_column(column.label, key=column.name, width=width)
                records: dict[RowKey, SelectedTableRecord[HudRecord]] = {}
                keys: dict[DisclosureKey, RowKey] = {}
                for (entity, record), cells in zip(entities.items(), rows):
                    native = self.add_row(*cells, height=None)
                    records[native], keys[entity] = SelectedTableRecord(entity, record), native
                self.records, self.entity_keys = records, keys
                self.scroll_to(x=offset.x, y=offset.y, animate=False, force=True)
            selected.place_cursor(self)
        if self.selected != previous:
            self.selection_changed()
        frame = self.query_ancestor(TeamFrameView)
        if any(table.has_focus for table in frame.query(TeamTable)):
            frame.focus_selection()

    @on(Resize)
    def on_resize(self) -> None:
        self.call_after_refresh(self.reconcile_source)

    @on(DataTable.RowHighlighted)
    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        event.stop()
        self.selection_highlighted()

    @on(DataTable.RowSelected)
    def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        event.stop()
        self.selection_highlighted()

    def cursor_up(self) -> None:
        DataTable.action_cursor_up(self)

    def cursor_down(self) -> None:
        DataTable.action_cursor_down(self)

    def open_selected(self) -> None:
        self.action_select_cursor()

    def selection_changed(self) -> None:
        frame = self.query_ancestor(TeamFrameView)
        selection = self.selected
        if selection.key == frame.selected.key:
            self.post_message(self.Selected(selection))

    def selection_highlighted(self) -> None:
        self.post_message(self.Selected(self.selected))


class GroupHeading(Bold, Static):
    """A team group's heading, coloured by the group's tone."""


class KeyedVerticalGroup(QueriedWidgetKeyedRows[type[HudRecord], TeamTable], ToadNode, VerticalGroup):
    """Composes QueriedWidgetKeyedRows, ToadNode, VerticalGroup."""


class TeamGroup(KeyedVerticalGroup):
    """One native band really contains its rows, including ready unheld plan phases."""

    row_type = TeamTable

    def __init__(self, section: HudSection) -> None:
        self.section = section
        self.heading = GroupHeading("", markup=False)
        self.table_body = VerticalGroup()
        super().__init__()
        self.call_after_refresh(self.render_section)

    def compose(self) -> ComposeResult:
        yield self.heading
        yield self.table_body

    @property
    def member_container(self) -> VerticalGroup:
        return self.table_body

    def row_key(self, row: TeamTable) -> type[HudRecord]:
        return row.source.record

    @property
    def sources(self) -> dict[type[HudRecord], ViewTable[HudRecord]]:
        return {table.record: table for table in self.section.tables}

    def create_row(self, key: type[HudRecord]) -> TeamTable:
        return TeamTable(self.sources[key])

    def update_row(self, key: type[HudRecord], row: TeamTable) -> None:
        source = self.sources[key]
        if row.source != source:
            row.present(source)

    def present(self, section: HudSection) -> None:
        self.section = section
        self.call_after_refresh(self.render_section)

    def render_section(self) -> None:
        colour = self.app.colours.colour(UnitTone.of(self.section.group.tone))
        self.heading.update(Content(self.section.heading()).stylize(Style(foreground=colour)))
        self.display = bool(self.section.records)
        keys = tuple(self.sources)
        self.reconcile_keys(keys, changed=frozenset(keys))


class TeamAlarm(ToadNode, Collapsible):
    """Core's compact section stays visible; expansion reveals every original record."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        # The alarm owns its one-line title's width.
        self._title.styles.width = "1fr"

    def __init__(self, group: type[AlarmGroup]) -> None:
        self.group = group
        self.original = Static("", markup=False)
        super().__init__(self.original, title=group.heading(), collapsed=True)
        self.display = False

    def present(self, section: AlarmSection, now: float) -> None:
        colour = self.app.colours.colour(UnitTone.of(section.display.group.tone))
        self.title = Content("\n".join(TeamHud.alarm_text((section,), now))).stylize(
            Style(foreground=colour))
        self.original.update("\n".join(TeamHud.alarm_detail((section,), now)))
        self.display = True


class RefreshDetail(AutoWidth, NoMargin, ActingButton):
    """Reads the selected record's detail again."""

    async def act(self) -> None:
        self.query_ancestor(TeamDetails).refresh_detail()


class TeamDetails(MroDispatch, ToadNode, Collapsible):
    """The selected record's own records, disclosed rather than dumped.

    This was an always-mounted VerticalGroup at the bottom of the window, so whatever row
    happened to be selected had its whole described record printed underneath the tables,
    along with a refresh button and a status line, whether or not anybody had asked for
    it: Tristan, 2026-11-08, "there's like a big block of random text at the bottom". It
    is the same shape TeamAlarm already uses in this file - a one-line title that stays
    visible, with the originals behind a disclosure - so the bottom of the window is one
    line and the detail is one keypress away.
    """

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        # The disclosure owns its one-line title's width, as the status row does.
        self._title.styles.width = "1fr"
        self._title.styles.height = 1
        self._title.styles.text_wrap = "nowrap"
        self._title.styles.text_overflow = "ellipsis"

    def __init__(self, teammate: ThreadIncarnation) -> None:
        self.teammate = teammate
        self.selection: TableSelection[HudRecord] = EmptyTableSelection()
        self.status = Static("", markup=False)
        self.original = VerticalGroup()
        self.original.display = False
        super().__init__(
            self.status, RefreshDetail("Read these records again", compact=True), self.original,
            title="", collapsed=True,
        )

    def say(self, line: str) -> None:
        """What the title says now. The status line inside repeats it for a reader who
        opened the disclosure and is watching the read happen."""
        self.title = line
        self.status.update(line)

    def present(self, selection: TableSelection[HudRecord]) -> None:
        if self.selection == selection:
            return
        self.selection = selection
        selection.present_to(self)

    @on(Mount)
    def on_mount(self) -> None:
        self.selection.present_to(self)

    def clear_selection(self) -> None:
        TeamDetailRead.cancel_all(self)
        self.original.display = False
        self.say("No records match the filter.")

    def show_selection(self, key: DisclosureKey, record: HudRecord) -> None:
        self.read_detail(SelectedTableRecord(key, record))

    def refresh_detail(self) -> None:
        self.selection.present_to(self)

    @handles(HudRecord)
    async def record_detail(self, card: HudRecord) -> object:
        return card

    @handles(Teammate)
    async def unit_detail(self, card: Teammate) -> object:
        access = self.app.coordination_access
        observed = await access.preparation.run_thread(access.observation.observed)
        return await observed.process.read(ReadOperation(str(observed.root), TeammateRead(
            frame_owner=self.teammate, unit=card.unit, orders=card.order_ids,
        )))

    @TeamDetailRead.work
    async def read_detail(self, selection: SelectedTableRecord[HudRecord]) -> None:
        self.original.display = False
        card = selection.record
        label = DisclosureText.describe(card).summary
        self.say(f"Reading the records behind {label}…")
        try:
            detail = await type(self).handler_for(type(card))(self, card)
        except (DeferredRead, ReadAgain, RelationViolationError, RouteChangedError,
                ToolRefusedError, UnreadableHistory, WorkBranchError) as error:
            if self.is_attached and self.selection == selection:
                self.say(f"Could not read the records behind {label}: {error}")
            return
        if not self.is_attached or self.selection != selection:
            return
        entry = DisclosureEntry(RecordKey(type(detail)), "The records behind this row",
                                DisclosureText.describe(detail))
        for view in self.original.query_children(DeclaredDisclosure):
            view.present(entry)
            break
        else:
            self.original.mount(DeclaredDisclosure(entry))
        self.original.display = True
        self.say(f"The records behind {label}")

    @on(Unmount)
    def on_unmount(self) -> None:
        TeamDetailRead.cancel_all(self)


class TeamHeading(Static):
    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.text_style = "bold reverse"


class TeamLoad(Bold, Static):
    """The team's status strip."""


class TeamFilter(FillWidth, Input):
    """Its look is its bases."""


class TeamActionButton(ActingButton):
    """Apply one source-bound Core offer; the button owns no parser or registry."""

    def __init__(self, command: BoardCommand) -> None:
        self.command = command
        super().__init__(command.label, compact=True)

    async def act(self) -> None:
        result = await self.app.preparation.run_thread(
            self.command.execute, self.app.coordination_access.open_current().core,
        )
        self.app.notify("\n".join(result.lines), title=self.command.label, markup=False)


class TeamActions(QueriedWidgetKeyedRows[BoardActionOffer, TeamActionButton], HorizontalGroup):
    """Keep unchanged action buttons while one recipient frame changes."""

    row_type = TeamActionButton

    def __init__(self, hud: TeamHud) -> None:
        self.commands = {
            command.offer: command for command in BoardCommand.for_hud(hud)
        }
        super().__init__()

    def row_key(self, row: TeamActionButton) -> BoardActionOffer:
        return row.command.offer

    def create_row(self, key: BoardActionOffer) -> TeamActionButton:
        return TeamActionButton(self.commands[key])

    def update_row(self, key: BoardActionOffer, row: TeamActionButton) -> None:
        return None

    @on(Mount)
    def on_mount(self) -> None:
        self.reconcile_keys(tuple(self.commands), changed=frozenset())

    def present(self, hud: TeamHud) -> None:
        commands = BoardCommand.for_hud(hud)
        self.commands = {command.offer: command for command in commands}
        if self.is_attached:
            self.reconcile_keys(tuple(self.commands), changed=frozenset())


class TeamFrameView(TeamMemberBoard, KeyedVerticalGroup):
    """Keep native groups, filters, selection and original details across frame replacement.

    `state` is the shared `TeamBoardState` owned by the parent `TeamPage`; its
    `filter_hud_sections` method applies the per-member text + needs-hand
    filter identically for both frontends."""

    row_type = TeamGroup

    def __init__(self, state: TeamBoardState, hud: TeamHud) -> None:
        self.state = state
        self.hud = hud
        self.selected: TableSelection[HudRecord] = EmptyTableSelection()
        self.shown: dict[type[HudGroup], HudSection] = {}
        self.heading = TeamHeading("", markup=False)
        self.status = TeamLoad("", markup=False)
        self.actions = TeamActions(hud)
        self.groups = VerticalGroup()
        self.filter = TeamFilter(placeholder="Filter team records")
        self.needs_hand = Checkbox("Needs hand")
        self.details = TeamDetails(hud.teammate)
        self.alarms = {group: TeamAlarm(group) for group in AlarmGroup.members_with(AlarmGroup)}
        super().__init__()
        self.call_after_refresh(self.render_frame)

    def compose(self) -> ComposeResult:
        yield self.heading
        yield self.status
        yield self.actions
        with HorizontalGroup():
            yield self.filter
            yield self.needs_hand
        yield self.groups
        yield from self.alarms.values()
        yield self.details

    def filtered_sections(self) -> dict[type[HudGroup], HudSection]:
        """Delegates to the shared `TeamMemberBoard.filtered_sections_for`."""
        return self.filtered_sections_for(self.filter.value, self.needs_hand.value)

    @property
    def member_container(self) -> VerticalGroup:
        return self.groups

    def row_key(self, row: TeamGroup) -> type[HudGroup]:
        return row.section.group

    def create_row(self, key: type[HudGroup]) -> TeamGroup:
        return TeamGroup(self.shown[key])

    def update_row(self, key: type[HudGroup], row: TeamGroup) -> None:
        row.present(self.shown[key])

    @on(Input.Changed)
    @on(Checkbox.Changed)
    def filter_changed(self) -> None:
        self.call_after_refresh(self.render_frame)

    @on(TeamTable.Selected)
    def highlight_record(self, event: TeamTable.Selected) -> None:
        event.stop()
        self.selected = event.selection
        self.details.present(self.selected)

    def present(self, hud: TeamHud) -> None:
        self.hud = hud
        self.actions.present(hud)
        self.call_after_refresh(self.render_frame)

    def focus_selection(self) -> None:
        for table in self.query(TeamTable):
            # Focus needs the prepared semantic record, not allocated native row keys.
            if self.selected.key in table.source.entities:
                table.focus(scroll_visible=False)
                break

    def render_frame(self) -> None:
        focused = any(table.has_focus for table in self.query(TeamTable))
        self.heading.update(f"Board for {self.hud.teammate.name}")
        now = time.time()
        self.status.update(self.hud.status_strip(now))
        for view in self.alarms.values():
            view.display = False
        for section in self.hud.alarms:
            self.alarms[section.display.group].present(section, now)
        previous = self.shown
        self.shown = self.filtered_sections()
        records = {key: record for section in self.shown.values() for table in section.tables
                   for key, record in table.entities.items()}
        self.selected = TableSelection[HudRecord].from_records(records, self.selected.key)
        self.details.present(self.selected)
        keys = tuple(self.shown)
        changed = frozenset(key for key in previous.keys() | self.shown.keys()
                            if previous.get(key) != self.shown.get(key))
        self.reconcile_keys(keys, changed=changed)
        if focused:
            self.call_after_refresh(self.focus_selection)


class TeamPanel(SidePadding, ModalPanel):
    """Its look is its bases."""


class HudError(StartsHidden, Static):
    native_theme = (NativeDeclaration.of(Styles.color, Variable(ErrorColour.name)),)



class HudRows(StableVerticalScroll):
    """Its look is its bases."""


class HudEmpty(Static):
    """Shown until the first team frame arrives."""


class TeamClose(DockedBottom, NoMargin, DismissButton):
    """Its look is its bases."""


class TeamPage(
    QueriedWidgetKeyedRows[ThreadIncarnation, TeamFrameView],
    CoreEventReceiver,
    DismissibleShadedScreen[None],
):
    """Current Core frames preserve table selection, focus and the conversation below.

    Owns a `TeamBoardState` — the toolkit-neutral owner shared with Qt's
    `QtTeamBoardScreen` — so both frontends apply the same team-name filter
    and route `TeamHudChanged` / `TeamHudFailed` through one place."""

    row_type = TeamFrameView

    def __init__(self, teammate: str = "") -> None:
        self.state = TeamBoardState(team_name_filter=teammate)
        super().__init__()

    @property
    def huds(self) -> tuple[TeamHud, ...]:
        return self.state.huds

    @property
    def member_container(self) -> HudRows:
        return self.query_one(HudRows)

    def row_key(self, row: TeamFrameView) -> ThreadIncarnation:
        return row.hud.teammate

    @property
    def frames(self) -> dict[ThreadIncarnation, TeamHud]:
        return {hud.teammate: hud for hud in self.state.huds}

    def create_row(self, key: ThreadIncarnation) -> TeamFrameView:
        return TeamFrameView(self.state, self.frames[key])

    def update_row(self, key: ThreadIncarnation, row: TeamFrameView) -> None:
        row.present(self.frames[key])

    def compose(self) -> ComposeResult:
        with TeamPanel():
            yield HudError("", markup=False)
            with HudRows():
                yield HudEmpty("Waiting for the team heartbeat.", markup=False)
            yield TeamClose("Close", compact=True)

    @on(Mount)
    def on_mount(self) -> None:
        access = self.app.coordination_access
        self.subscribe_core(access.events)
        access.show_team(self, True, self.state.selection)

    @on(Unmount)
    def on_unmount(self) -> None:
        self.app.coordination_access.show_team(self, False, self.state.selection)
        self.close_core_events()

    @handles(TeamHudChanged)
    async def hud_changed(self, event: TeamHudChanged) -> None:
        error = self.query_one(HudError)
        error.update("")
        error.display = False
        cut = TeamBoardState.apply_update(self.state, event.cut)
        keys = tuple(hud.teammate for hud in cut.huds)
        self.reconcile_keys(keys, changed=cut.changed)
        self.query_one(HudEmpty).display = not cut.huds

    @handles(TeamHudFailed)
    def hud_failed(self, event: TeamHudFailed) -> None:
        self.state.apply_hud_failure(event.error)
        notice = self.query_one(HudError)
        notice.update(f"Team rows unavailable: {' '.join(str(event.error).splitlines())}")
        notice.display = True
