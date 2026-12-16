from __future__ import annotations

from collections.abc import Awaitable, Callable

from agent_comms.ui_model.message_category import MessageCategory, all_categories
from rich.style import Style
from textual import containers, on
from textual._measurement import INDEPENDENT_HEIGHT, height_dependency
from textual.css.native import NativeDeclaration, Variable
from textual.css.styles import Styles
from textual.events import Hide, Mount, Show, Unmount
from textual.geometry import Spacing
from textual.layout import WidgetPlacement
from textual.layouts.grid import GridLayout
from textual.view import AUTO, FILL
from textual.widgets import Static
from toad.native_style import AutoVertical, HiddenScreenOverlay
from toad.block_navigation import SeparatedBlock, require_blocks
from toad.category_filter import CategoryFilterView
from toad.client.history_notifications import HistoryNotifications, SourceNotifications
from toad.messages import QueueEvidenceOwner
from toad.native_style import (
    AutoHeight,
    AutoSidePadding,
    AutoWidth,
    CenteredChildren,
    CenteredText,
    DockedBottom,
    FillWidth,
    PrimaryText,
)
from toad.project_path_owner import ProjectPathOwner
from toad.view_actions import LatestJumpBar
from toad.widgets.history_anchor import HistoryWindow
from toad.widgets.transcript_history import JumpToLatest, LineHistory
from toad.widgets.transcript_lines import LineTarget
from ui_theme.scheme import SurfaceHoverColour


def trim_trailing_margin(placements: list[WidgetPlacement]) -> list[WidgetPlacement]:
    if placements:
        last = placements[-1]
        top, right, _, left = last.margin
        placements[-1] = last._replace(margin=Spacing(top, right, 0, left))
    return placements


class Loading(PrimaryText, SeparatedBlock, Static):
    """A transient notice inherits native outside-border separation."""


class Contents(HistoryNotifications, LineTarget, containers.VerticalGroup, can_focus=False):
    CACHE_SUBTREE_GEOMETRY = True
    BLANK = True
    NOTIFICATION_GROUP = "message-notifications"

    @property
    def notification_root(self):
        root = ProjectPathOwner.containing(self).coordination_root
        if root is None:
            raise ValueError("Notification observation requires a bound thread root")
        return root

    def report_queue_evidence(self) -> None:
        self.query_ancestor(QueueEvidenceOwner).queue_evidence_changed()

    def run_notification_work(self, work: Awaitable[None]) -> None:
        self.run_worker(work, group=self.NOTIFICATION_GROUP, exclusive=True)

    def check_notifications_after_refresh(self) -> None:
        self.call_after_refresh(self.check_notifications)

    @on(Mount)
    def on_mount(self) -> None:
        self.call_after_refresh(self.check_notifications)

    @on(Unmount)
    def on_unmount(self) -> None:
        self.stop_history_notifications()

    @on(Hide)
    def on_hide(self) -> None:
        self.stop_history_notifications()

    @on(Show)
    def on_show(self) -> None:
        self.call_after_refresh(self.check_notifications)

    def line_histories(self):
        """Visit history containers without entering their rich bodies."""

        pending = list(reversed(self.children))
        while pending:
            child = pending.pop()
            if isinstance(child, LineHistory):
                yield child
                pending.extend(reversed(child.children))

    @property
    def can_draw_on_screen(self):
        return self.is_attached and self.is_on_screen

    def notification_targets(self) -> tuple[SourceNotifications, ...]:
        return tuple(
            history
            for history in self.screen._compositor.visible_widgets
            if isinstance(history, SourceNotifications)
            and history.notification_view is self
        )

    @property
    def line_width(self) -> int:
        """The native width of full-width history rows prepared before mounting."""
        return self.content_size.width

    @property
    def selected_categories(self) -> frozenset[type[MessageCategory]]:
        return all_categories()

    async def prepare_history(
        self,
        history: LineHistory,
        current: Callable[[], bool],
        *,
        window: HistoryWindow,
    ) -> None:
        """Supply a laid-out native target before its detached history prepares rows."""
        if not self.line_width:
            await self.screen.layout_in_steps()
        rows, _limit = window.latest_limits(history.budget)
        await history.prepare_rows(
            current,
            window=window,
            target=self,
            selected=self.selected_categories,
            rows_needed=rows,
        )

    @height_dependency(INDEPENDENT_HEIGHT)
    def process_layout(
        self, placements: list[WidgetPlacement]
    ) -> list[WidgetPlacement]:
        return trim_trailing_margin(placements)


class ConversationContents(Contents):
    """Conversation ordering and categories compose with the native row container."""

    def notification_targets(self):
        return (
            *super().notification_targets(),
            *(
                target
                for child in self.screen._compositor.visible_widgets
                if child.parent is self
                for target in child.notification_targets()
            ),
        )

    @property
    def selected_categories(self) -> frozenset[type[MessageCategory]]:
        return (
            self.query_ancestor(CategoryFilterView).visible_categories
            if self.is_attached
            else all_categories()
        )

    @staticmethod
    def _requires_resort(before: object, after: object, orders: set[object]) -> bool:
        if before is not None or after is not None:
            return True
        return len(orders) != 1

    def mount(self, *widgets, before=None, after=None):
        blocks = require_blocks(widgets)
        orders = {block.conversation_order for block in blocks}
        if self._requires_resort(before, after, orders):
            mounted = super().mount(*blocks, before=before, after=after)
            self.sort_children(key=lambda block: block.conversation_order)
        else:
            # Children stay ordered, so blocks of one order go after the last
            # child not above it: a live append (the common case) lands at the
            # tail without visiting, sorting or relaying out the conversation.
            (order,) = orders
            children = self.children
            index = len(children)
            for index in range(len(children), 0, -1):
                if children[index - 1].conversation_order <= order:
                    break
            else:
                index = 0
            if index == len(children):
                mounted = super().mount(*blocks)
            else:
                mounted = super().mount(*blocks, before=children[index])
        # Registration supplies the history's real parent before its filter
        # prepares a projection; both still happen before first mount/paint.
        selected = self.selected_categories
        for widget in blocks:
            widget.apply_message_filter(selected)
        self.call_after_refresh(self.check_notifications)
        return mounted


class ContentsGrid(AutoHeight, containers.Grid):
    """The cursor rail's column beside the conversation's rows."""

    BLANK = True

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.grid_size_columns = 2
        self.styles.grid_columns = (1, FILL)
        self.styles.grid_rows = (AUTO,)

    @height_dependency(INDEPENDENT_HEIGHT)
    def pre_layout(self, layout) -> None:
        assert isinstance(layout, GridLayout)
        layout.stretch_height = True


class JumpBar(
    LatestJumpBar,
    HiddenScreenOverlay,
    DockedBottom,
    FillWidth,
    CenteredChildren,
    containers.Center,
):
    """A transparent row floated over the window's foot; only its button shows."""

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.layer = "float"
        self.styles.height = 3
        self.styles.visibility = "hidden"

    @property
    def jump_shown(self) -> bool:
        return bool(self.display)

    def show_jump(self, shown: bool) -> None:
        self.display = shown


class BackToBottom(PrimaryText, CenteredText, AutoWidth, AutoSidePadding, JumpToLatest):
    """Two rows of its own: JumpToLatest is one row, and this one names its key below.

    CenteredText because its rows are different widths: the key row is shorter than the
    name above it and would otherwise start at the left edge.
    """

    native_theme = (NativeDeclaration.of(Styles.background, Variable(SurfaceHoverColour.name)),)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.visibility = "visible"
        self.styles.text_style = Style(bold=True)


class PromptStack(DockedBottom, AutoVertical):
    """The controls docked under the window: activity, goal and prompt."""
