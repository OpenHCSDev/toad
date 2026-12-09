"""What a thread heads, drawn in its bar as the sidebar draws threads and channels: one row per
node of the branch, a group's members under its row while it is open."""

from __future__ import annotations

from agent_comms.transport.asked_questions import AskedQuestion
from agent_comms.transport.background_runs import BackgroundRun
from agent_comms.transport.tools.sidebar import BranchGroup
from textual.content import Content
from textual.widgets import Static

from toad.client.branch_view import BranchView
from toad.client.question_form import QuestionForm
from toad.client.sidebar_lines import MemberGroupLine
from toad.client.thread_branch import BranchGroupMember, BranchLine
from toad.native_style import AutoHeight, NoPadding, PointerCursor
from toad.tone_paint import AlternatingTone
from toad.widget_actions import Activates
from toad.widgets.keyed_rows import PlacedWidgetKeyedRows
from toad.widgets.selection import HoverSelection
from toad.widgets.sidebar_tree import DetailedRow, Disclosure, TargetTree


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


class BranchTextRow(BranchRow, DetailedRow, NoPadding, PointerCursor, HoverSelection, AlternatingTone,
                    Activates, Static, can_focus=True):
    """A row that opens nothing in the workspace: a group, a run or a question."""

    def __init__(self, node: object) -> None:
        super().__init__("", markup=False)
        self.node = node
        self.line_detail = ""

    def detail(self) -> str:
        return self.line_detail

    def draw(self, title: Content, detail: str, tooltip: str = "") -> None:
        self.line_detail = detail
        self.tooltip = Content(tooltip) if tooltip else None
        self.update(self.with_detail(title), layout=False)

    def presentation_of(self, node: object, tree: BranchTree) -> tuple[Content, str] | tuple[Content, str, str]:
        raise NotImplementedError

    def present(self, node: object, tree: BranchTree) -> None:
        self.node = node
        self.draw(*self.presentation_of(node, tree))

    @property
    def tree(self) -> BranchTree:
        return self.query_ancestor(BranchTree)

    def activate(self) -> None:
        """A row with nothing to open."""

    def open_selected(self) -> None:
        self.activate()

    def expand_members(self, expanded: bool) -> None:
        """A row that heads nothing has no members to show."""


class BranchGroupRow(BranchGroupMember, MemberGroupLine, BranchTextRow, shows=(BranchGroup,)):
    """One kind of thing the thread heads, over the members its group lists."""

    @classmethod
    def row_key(cls, node: BranchGroup) -> str:
        return node.label

    @classmethod
    def open_for(cls, node: BranchGroup, tree: BranchTree) -> bool:
        return tree.open_groups.get(node.label, bool(node.live))

    def presentation_of(self, node: BranchGroup, tree: BranchTree) -> tuple[Content, str]:
        badge = Disclosure.badge(self.app.colours, self.open_for(node, tree))
        return Content.assemble(badge, node.label), node.summary()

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


class RunRow(BranchTextRow, shows=(BackgroundRun,)):
    """A background run: its work over where it stands."""

    @classmethod
    def row_key(cls, node: BackgroundRun) -> str:
        return node.run_id

    def presentation_of(self, node: BackgroundRun, tree: BranchTree) -> tuple[Content, str, str]:
        return Content(node.work), node.state.summary, str(node.log)


class QuestionRow(BranchTextRow, shows=(AskedQuestion,)):
    """Something the thread asks the person: activating it opens the form it is answered in."""

    @classmethod
    def row_key(cls, node: AskedQuestion) -> str:
        return node.question_id

    def presentation_of(self, node: AskedQuestion, tree: BranchTree) -> tuple[Content, str]:
        return Content(f"? {QuestionForm.of(node.question).summary}"), "Asks you · Enter to answer"

    def activate(self) -> None:
        self.tree.strip.open_question(self.node)


class BranchFailureRow(BranchTextRow, shows=(BaseException,)):
    """Why the branch could not be read."""

    @classmethod
    def row_key(cls, node: BaseException) -> str:
        return "__branch_failure__"

    def presentation_of(self, node: BaseException, tree: BranchTree) -> tuple[Content, str, str]:
        return Content("What it runs could not be read"), str(node).partition("\n")[0], str(node)


class BranchMembers(PlacedWidgetKeyedRows[tuple[type, str]]):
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
            self._present_row(key)
        else:
            self.member_container.call_later(self._present_row, key)

    def _present_row(self, key: tuple[type, str]) -> None:
        """Draw a row that is mounted: its ink and its tones are the app's."""
        if key in self.shown and key in self.rows:
            self.rows[key].present(self.shown[key][0], self.member_container)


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
    def navigation_root(self):
        return self.strip.coordination.observation.observed().root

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
        return ()

    @property
    def current_rows(self):
        return ()
