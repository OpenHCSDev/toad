"""What a thread heads, drawn in its bar as the sidebar draws threads and channels: one row per
node of the branch, a group's members under its row while it is open."""

from __future__ import annotations

from agent_comms.messaging.channel_targets import OneChannel
from agent_comms.messaging.channels import PersonalChannel
from agent_comms.registry.threads import Thread
from agent_comms.transport.asked_questions import AskedQuestion
from agent_comms.transport.background_runs import BackgroundRun
from agent_comms.transport.tools.sidebar import BranchGroup
from textual.content import Content
from textual.widgets import Static

from toad.client.branch_view import BranchView
from toad.client.question_form import QuestionForm
from toad.client.sidebar_lines import MemberGroupLine
from toad.client.thread_branch import BranchLine
from toad.native_style import AutoHeight, NoPadding, PointerCursor
from toad.navigation_target import KnownThreadTarget, channel_target
from toad.tone_paint import AlternatingTone
from toad.widget_actions import Activates
from toad.widgets.comms_sidebar import CommsSidebar, ThreadStatusRow
from toad.widgets.keyed_rows import WidgetKeyedRows
from toad.widgets.selection import HoverSelection
from toad.widgets.sidebar_tree import DetailedRow, ListedRow, TargetTree


class BranchRow(BranchLine):
    """The rows the TUI's bar draws for a thread's branch."""

    @classmethod
    def for_node(cls, node: object, strip: BranchTree) -> BranchRow:
        return cls.drawn(node)

    @classmethod
    def drawn(cls, node: object) -> BranchRow:
        return cls(node)

    @classmethod
    def row_key(cls, node: object) -> str:
        """What names the row among the branch's rows."""
        raise NotImplementedError

    def present(self, node: object, tree: BranchTree) -> None:
        """Draw `node` as it is now."""
        raise NotImplementedError

    @classmethod
    def open_for(cls, node: object, tree: BranchTree) -> bool:
        """Whether what `node` holds is drawn under it."""
        return False

    @property
    def target_rows(self) -> tuple[ListedRow, ...]:
        """The row itself, when it opens a destination."""
        return ()


class BranchTextRow(BranchRow, DetailedRow, NoPadding, PointerCursor, HoverSelection, AlternatingTone,
                    Activates, Static, can_focus=True):
    """A row that opens nothing in the workspace: a group, a run or a question."""

    def __init__(self, node: object) -> None:
        super().__init__("", markup=False)
        self.node = node
        self.line_detail = ""

    def detail(self) -> str:
        return self.line_detail

    def draw(self, title: str, detail: str, tooltip: str = "") -> None:
        self.line_detail = detail
        self.tooltip = Content(tooltip) if tooltip else None
        self.update(self.with_detail(Content(title)), layout=False)

    @property
    def tree(self) -> BranchTree:
        return self.query_ancestor(BranchTree)

    def activate(self) -> None:
        """A row with nothing to open."""

    def open_selected(self) -> None:
        self.activate()

    def expand_members(self, expanded: bool) -> None:
        """A row that heads nothing has no members to show."""


class BranchTargetRow(BranchRow):
    """A row that opens a destination, as the sidebar's rows do."""

    @property
    def target_rows(self) -> tuple[ListedRow, ...]:
        return (self,)


class PersonalChannelRow(BranchTargetRow, DetailedRow, NoPadding, PointerCursor, ListedRow, shows=(PersonalChannel,)):
    """The thread's own channel: activating it opens the group chat with it and its subagents."""

    @classmethod
    def shown_in(cls, node: PersonalChannel, strip: BranchTree) -> bool:
        return strip.strip.channel_observed(node.name)

    @classmethod
    def drawn(cls, node: PersonalChannel) -> PersonalChannelRow:
        return cls(channel_target(node.name), node.name)

    @classmethod
    def row_key(cls, node: PersonalChannel) -> str:
        return node.name

    def detail(self) -> str:
        return "Group chat with this thread and its subagents"

    def present(self, node: PersonalChannel, tree: BranchTree) -> None:
        prefix = self.status_prefix(tree.strip.channel_badge(node.name))
        self.update(self.with_detail(Content(f"{prefix}{node.name}")), layout=False)


class BranchGroupRow(MemberGroupLine, BranchTextRow, shows=(BranchGroup,)):
    """One kind of thing the thread heads, over what of it is live and what has ended."""

    @classmethod
    def shown_in(cls, node: BranchGroup, strip: BranchTree) -> bool:
        return bool(node.live or node.ended_count)

    @classmethod
    def row_key(cls, node: BranchGroup) -> str:
        return node.label

    @classmethod
    def nodes(cls, node: BranchGroup) -> tuple[object, ...]:
        return (*node.live, *node.ended)

    @classmethod
    def open_for(cls, node: BranchGroup, tree: BranchTree) -> bool:
        return tree.open_groups.get(node.label, bool(node.live))

    def present(self, node: BranchGroup, tree: BranchTree) -> None:
        self.node = node
        arrow = "▾" if self.open_for(node, tree) else "▸"
        self.draw(f"{arrow} {node.label}", node.summary())

    @property
    def members_open(self) -> bool:
        return self.open_for(self.node, self.tree)

    def show_members(self, shown: bool) -> None:
        self.tree.open_groups[self.node.label] = shown
        self.tree.sync()

    def activate(self) -> None:
        self.toggle_members()

    def expand_members(self, expanded: bool) -> None:
        if self.members_open != expanded:
            self.toggle_members()


class SubagentRow(BranchTargetRow, ThreadStatusRow, shows=(Thread,)):
    """A thread working inside this one's turns: the sidebar's own thread row, drawn once the
    observation has brought it."""

    @classmethod
    def shown_in(cls, node: Thread, strip: BranchTree) -> bool:
        return node.name in strip.thread_rows

    @classmethod
    def drawn(cls, node: Thread) -> SubagentRow:
        return cls(KnownThreadTarget(node.name, node.incarnation), node.name)

    @classmethod
    def row_key(cls, node: Thread) -> str:
        return node.name

    def present(self, node: Thread, tree: BranchTree) -> None:
        self.show(tree.thread_rows[node.name])


class RunRow(BranchTextRow, shows=(BackgroundRun,)):
    """A background run: its work over where it stands."""

    @classmethod
    def row_key(cls, node: BackgroundRun) -> str:
        return node.run_id

    def present(self, node: BackgroundRun, tree: BranchTree) -> None:
        self.draw(node.work, node.state.summary, str(node.log))


class QuestionRow(BranchTextRow, shows=(AskedQuestion,)):
    """Something the thread asks the person: activating it opens the form it is answered in."""

    @classmethod
    def row_key(cls, node: AskedQuestion) -> str:
        return node.question_id

    def present(self, node: AskedQuestion, tree: BranchTree) -> None:
        self.node = node
        self.draw(f"? {QuestionForm.of(node.question).summary}", "Asks you · Enter to answer")

    def activate(self) -> None:
        self.tree.strip.open_question(self.node)


class BranchFailureRow(BranchTextRow, shows=(BaseException,)):
    """Why the branch could not be read."""

    @classmethod
    def row_key(cls, node: BaseException) -> str:
        return "__branch_failure__"

    def present(self, node: BaseException, tree: BranchTree) -> None:
        self.draw("What it runs could not be read", str(node).partition("\n")[0], str(node))


class BranchMembers(WidgetKeyedRows[tuple[type, str]]):
    """The rows of one thread's branch, kept by kind and key through every redraw."""

    def __init__(self, tree: BranchTree) -> None:
        self.member_container = tree
        self.rows: dict[tuple[type, str], BranchRow] = {}
        self.shown: dict[tuple[type, str], tuple[object, int]] = {}

    def show(self, drawn: dict[tuple[type, str], tuple[object, int]]) -> None:
        self.shown = drawn
        self.reconcile_keys(drawn, changed=frozenset(drawn))

    def create_row(self, key: tuple[type, str]) -> BranchRow:
        node, depth = self.shown[key]
        row = key[0].for_node(node, self.member_container)
        row.styles.margin = (0, 0, 0, depth * self.member_container.member_indent)
        return row

    def update_row(self, key: tuple[type, str], row: BranchRow) -> None:
        if row.is_attached:
            self.present(key)
        else:
            self.member_container.call_later(self.present, key)

    def present(self, key: tuple[type, str]) -> None:
        """Draw a row that is mounted: its ink and its tones are the app's."""
        if key in self.shown and key in self.rows:
            self.rows[key].present(self.shown[key][0], self.member_container)

    def place_row(self, row: BranchRow, index: int) -> None:
        row.place(index)


class BranchTree(AutoHeight, TargetTree):
    """The branch of the thread its bar shows."""

    navigation_groups = ()

    def __init__(self, strip: BranchView) -> None:
        super().__init__()
        self.strip = strip
        self.members = BranchMembers(self)
        self.open_groups: dict[str, bool] = {}
        """The groups the reader opened or closed, by label."""

    @property
    def thread_rows(self):
        return self.strip.thread_rows

    @property
    def navigation_root(self):
        return self.strip.coordination.observation.observed().root

    def row_menu_context(self, row: ListedRow):
        """The sidebar's context for the same target: what its menu offers there it offers here."""
        sidebar = self.screen.query_one(CommsSidebar)
        return row.target.menu_context(sidebar, mode_name=sidebar.open_views.get(row.target_name),
                                       channel=OneChannel(row.target_name))

    def sync(self) -> None:
        if self.is_attached and not self.is_leaving:
            self.members.show(dict(self.drawn((*self.strip.branch, *self.strip.branch_failures), 0)))
            self.display = bool(self.members.rows)

    def drawn(self, nodes, depth: int):
        """Each shown node under its row's key, a group's members after it while it is open."""
        for node in nodes:
            line = BranchRow.showing(type(node).__mro__)
            if not line.shown_in(node, self):
                continue
            yield (line, line.row_key(node)), (node, depth)
            if line.open_for(node, self):
                yield from self.drawn(line.nodes(node), depth + 1)

    @property
    def rows(self) -> list[BranchRow]:
        return list(self.children)

    def rows_for_target(self, target):
        return tuple(row for child in self.children for row in child.target_rows if target.matches(row.target))

    @property
    def current_rows(self):
        return self.rows_for_target(self.app.workspace_sessions.visible_target(self.navigation_root))
