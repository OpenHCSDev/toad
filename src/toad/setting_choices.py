"""Preference choices own their effects and external presentation values."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from random import choice
from threading import Lock
from typing import ClassVar, Literal

from agent_comms.nominal.declared_choice import DeclaredChoice, TitledChoice
from metaclass_registry import AbstractHooksMeta
from rich.cells import cell_len, set_cell_size

from toad.acp.status import ToolCallStatus
from toad.client.platform import DesktopService, host
from toad.geometry import Spacing
from toad.sidebar_placement import ChannelsSidebarPlacement, SidebarPlacement, ThreadSidebarPlacement
from toad.client.switch_toast import (
    CurrentToastRun,
    NeighborToastRun,
    PlacedToastRun,
    SeparatorToastRun,
    SwitchToastCard,
    ToastLabel,
    ToastRun,
)


@dataclass(frozen=True)
class SchemeName:
    """A setting holding a colour scheme's name: `Annotated[str, SchemeName()]`.

    Any name can be stored; which schemes exist is known to the running app,
    which offers them in the form and reports a stored one it does not have.
    """


class Expansion(DeclaredChoice, affix="Expansion"):
    @classmethod
    @abstractmethod
    def should_expand(cls, status) -> bool: ...

    @classmethod
    def expands_preview(cls, status: ToolCallStatus, preview_fits: Callable[[], bool]) -> bool:
        """A completed call opens to show its patch preview when the preview fits."""
        return status.completed and preview_fits()


class NeverExpansion(Expansion):
    @classmethod
    def expands_preview(cls, status: ToolCallStatus, preview_fits: Callable[[], bool]) -> bool:
        return False

    @classmethod
    def should_expand(cls, status) -> bool:
        return False


class AlwaysExpansion(Expansion):
    @classmethod
    def should_expand(cls, status) -> bool:
        return True


class SuccessExpansion(TitledChoice, Expansion):
    title = "Success only"

    @classmethod
    def should_expand(cls, status) -> bool:
        return status.completed


class FailExpansion(TitledChoice, Expansion):
    title = "Fail only"

    @classmethod
    def should_expand(cls, status) -> bool:
        return status.failed


class BothExpansion(SuccessExpansion, FailExpansion):
    title = "Fail and success"

    @classmethod
    def should_expand(cls, status) -> bool:
        return SuccessExpansion.should_expand(status) or FailExpansion.should_expand(
            status
        )


class UnreadCount(DeclaredChoice, affix="UnreadCount"):
    """Whether a row marks that it has messages it has not shown you.

    One owner for the decision, because four places were each deciding it: a channel on
    the welcome screen, a channel group header, a sidebar row and a session tab. Each
    still places the badge its own way, which is a real difference; whether there is one
    at all is not, and a reader on a narrow terminal wants those columns back.

    What the mark looks like belongs to the unread presentation itself, which already
    owns whether anything is unread; this family only decides whether to show it.
    """

    @classmethod
    @abstractmethod
    def badge(cls, unread) -> str:
        """The mark to show for ``unread``, or nothing."""


class ShownUnreadCount(UnreadCount):
    @classmethod
    def badge(cls, unread) -> str:
        return unread.badge


class HiddenUnreadCount(UnreadCount):
    @classmethod
    def badge(cls, unread) -> str:
        return ""


class SessionBar(DeclaredChoice, affix="SessionBar"):
    @classmethod
    @abstractmethod
    def shown(cls, count: int) -> bool: ...


class AlwaysSessionBar(SessionBar):
    @classmethod
    def shown(cls, count: int) -> bool:
        return True


class MultipleSessionBar(TitledChoice, SessionBar):
    title = "When there are multiple sessions"

    @classmethod
    def shown(cls, count: int) -> bool:
        return count > 1


class NeverSessionBar(SessionBar):
    @classmethod
    def shown(cls, count: int) -> bool:
        return False


class NotificationPolicy(DeclaredChoice, affix="Notification"):
    desktop: ClassVar[DesktopService] = host.desktop()
    sending: ClassVar[Lock] = Lock()

    @classmethod
    def deliver(cls, app, message: str, *, title: str = "", sound: str | None = None) -> None:
        """Shared delivery belongs to the policy that admits it."""
        if not cls.enabled(app.app_focus):
            return

        notification = cls.desktop.notification()
        notification.message = message
        notification.title = title
        notification.application_name = host.application_name
        if sound and app.settings.notifications.enable_sounds:
            notification.audio = str(files("toad.data").joinpath(f"sounds/{sound}.wav"))
        notification.icon = str(files("toad.data").joinpath("images/frog.png"))
        with cls.sending:
            NotificationPolicy.desktop = NotificationPolicy.desktop.send(app, notification)

    @classmethod
    @abstractmethod
    def enabled(cls, focused: bool) -> bool: ...


class NeverNotification(NotificationPolicy):
    @classmethod
    def enabled(cls, focused: bool) -> bool:
        return False


class BlurNotification(TitledChoice, NotificationPolicy):
    title = "When app is not focused"

    @classmethod
    def enabled(cls, focused: bool) -> bool:
        return not focused


class AlwaysNotification(NotificationPolicy):
    @classmethod
    def enabled(cls, focused: bool) -> bool:
        return True


class Scrollbar(DeclaredChoice, affix="Scrollbar"):
    """The conversation's vertical scrollbar, declared once by each member: `size` is the
    width it takes beside the text, in cells; `overlay` is the width it draws over the text
    while the conversation moves, gone a moment after. A terminal cannot draw over its text,
    so Textual shows only `size`; Qt shows both."""

    size: ClassVar[int]
    overlay: ClassVar[int] = 0

    @classmethod
    def for_host(cls) -> type[Scrollbar]:
        """The platform's default: a touch platform scrolls by finger, so its bar only shows
        while the conversation moves and leaves the text its whole width; on a desktop the
        bar stays beside the text to be grabbed."""
        return host.select({"android": TransientScrollbar, "*": NormalScrollbar})


class NormalScrollbar(Scrollbar):
    size = 2


class ThinScrollbar(Scrollbar):
    size = 1


class TransientScrollbar(Scrollbar):
    """Drawn over the text while it scrolls, then faded out; it takes no width."""

    size = 0
    overlay = 1


class HiddenScrollbar(Scrollbar):
    size = 0


class InputBox(DeclaredChoice, affix="InputBox"):
    """How much room the prompt takes around the text being typed.

    The base is the compact prompt; a member overrides only the room it changes.
    """

    label_padding: ClassVar[Spacing] = Spacing(0, 1, 0, 1)
    agent_info_padding: ClassVar[Spacing] = Spacing(0, 1, 0, 1)
    frame_margin: ClassVar[Spacing] = Spacing(0, 0, 0, 0)
    frame_padding: ClassVar[Spacing] = Spacing(0, 0, 0, 0)
    qt_border_pixels: ClassVar[int] = 0
    """Vertical pixels taken by the Qt prompt frame's border."""
    border_style: ClassVar[str] = ""
    """The line the terminal draws around the text and its label, as a Textual border type;
    none when empty."""

    @classmethod
    def qt_frame_sheet(cls, field: str, colour: str) -> str:
        """Qt stylesheet for ``#prompt-frame`` under this box style."""
        return f"#prompt-frame {{ background: {field}; border: none }}"

    @classmethod
    def info_bar_margin(cls, footer: bool) -> Spacing:
        """Room beside the info bar; it lines up with the footer's keys while one is shown."""
        space = int(footer)
        return Spacing(0, space, 0, space)


class NormalInputBox(TitledChoice, InputBox):
    """The classic prompt: a bordered, padded box above the info bar."""

    title = "Normal (bordered and padded)"
    frame_padding = Spacing(0, 1, 0, 0)
    qt_border_pixels = 2
    border_style = "round"

    @classmethod
    def qt_frame_sheet(cls, field: str, colour: str) -> str:
        return f"#prompt-frame {{ background: {field}; border: 1px solid {colour}; border-radius: 2px }}"

    @classmethod
    def info_bar_margin(cls, footer: bool) -> Spacing:
        return Spacing(0, 1, 0, 1)


class CompactInputBox(TitledChoice, InputBox):
    title = "Compact (no border)"


class FlushInputBox(TitledChoice, InputBox):
    """No room at all: the label, the text and the info bar touch the screen edge."""

    title = "Flush (no border or spacing)"
    label_padding = Spacing(0, 1, 0, 0)
    agent_info_padding = Spacing(0, 0, 0, 0)

    @classmethod
    def info_bar_margin(cls, footer: bool) -> Spacing:
        return Spacing(0, 0, 0, 0)


class ColumnAlignment(DeclaredChoice, affix="ColumnAlignment"):
    """Where a width-constrained conversation sits in its session's contents."""

    horizontal: ClassVar[Literal["left", "center", "right"]]
    """The session contents declare this alignment for the conversation column."""
    share: ClassVar[float]
    """How much of the free width lies before the column."""


class LeftColumnAlignment(ColumnAlignment):
    horizontal = "left"
    share = 0.0


class CenterColumnAlignment(ColumnAlignment):
    horizontal = "center"
    share = 0.5


class RightColumnAlignment(ColumnAlignment):
    horizontal = "right"
    share = 1.0


class NavigationBarPosition(DeclaredChoice, affix="NavigationBar"):
    """Where the workspace's navigation bar (menu, history arrows and tabs) sits."""

    yields_to_keyboard: ClassVar[bool] = False
    """Bottom-docked bars hide while a touch soft keyboard is open so the composer sits flush
    above the keyboard instead of floating over dead chrome."""
    qt_separator_edge: ClassVar[str]
    """Qt CSS border property separating the navigation bar from the adjacent workspace chrome."""

    @classmethod
    @abstractmethod
    def around[W](cls, navigation: W, body: W) -> tuple[W, W]:
        """The navigation bar and the conversation row, top to bottom."""

    @classmethod
    def place(cls, navigation, body) -> None:
        """Move an open navigation bar to this side of its conversation row."""
        upper, lower = cls.around(navigation, body)
        navigation.screen.move_child(lower, after=upper)


class TopNavigationBar(NavigationBarPosition):
    qt_separator_edge = "border-bottom"

    @classmethod
    def around[W](cls, navigation: W, body: W) -> tuple[W, W]:
        return navigation, body


class BottomNavigationBar(NavigationBarPosition):
    yields_to_keyboard = True
    qt_separator_edge = "border-top"

    @classmethod
    def around[W](cls, navigation: W, body: W) -> tuple[W, W]:
        return body, navigation


class NavigationCarrier:
    """A bar that can carry the menu and history arrows: the tab bar or a sidebar."""


class NavigationCarriers(ABC):
    """The workspace's bars that can carry the menu and history arrows."""

    navigation: NavigationCarrier

    @abstractmethod
    def sidebar_carrier(self, placement: type[SidebarPlacement]) -> NavigationCarrier:
        """The open, loaded bar with this placement; the tab bar while it is folded or absent,
        so the arrows are never lost."""


class NavigationControlsRow(metaclass=AbstractHooksMeta):
    """The menu and history arrows inside the row they share with their bar."""

    @abstractmethod
    def move_to_start(self) -> None: ...

    @abstractmethod
    def move_to_end(self) -> None: ...


class NavigationControlsBar(DeclaredChoice, affix="NavigationControls"):
    """The bar the menu and history arrows ride on: the tab bar, or the message or settings
    bar while that bar is open and loaded."""

    @classmethod
    @abstractmethod
    def carrier(cls, bars: NavigationCarriers) -> NavigationCarrier:
        """The bar whose copy of the controls shows."""


class TabBarNavigationControls(NavigationControlsBar):
    @classmethod
    def carrier(cls, bars: NavigationCarriers) -> NavigationCarrier:
        return bars.navigation


class SidebarNavigationControls(NavigationControlsBar, declared_name=None):
    placement: ClassVar[type[SidebarPlacement]]

    @classmethod
    def carrier(cls, bars: NavigationCarriers) -> NavigationCarrier:
        return bars.sidebar_carrier(cls.placement)


class MessageBarNavigationControls(SidebarNavigationControls):
    """The bar listing every channel and thread."""

    placement = ChannelsSidebarPlacement


class SettingsBarNavigationControls(SidebarNavigationControls):
    """The bar naming the viewed tab, with its settings, actions and panels."""

    placement = ThreadSidebarPlacement


class NavigationControlsSide(DeclaredChoice, affix="NavigationControlsSide"):
    """Which end of its bar the menu and history arrows sit at."""

    @classmethod
    @abstractmethod
    def place(cls, controls: NavigationControlsRow) -> None:
        """Move the controls to this end of their row."""


class LeftNavigationControlsSide(NavigationControlsSide):
    @classmethod
    def place(cls, controls: NavigationControlsRow) -> None:
        controls.move_to_start()


class RightNavigationControlsSide(NavigationControlsSide):
    @classmethod
    def place(cls, controls: NavigationControlsRow) -> None:
        controls.move_to_end()


def _clip_toast_cells(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if cell_len(text) <= limit:
        return text
    if limit == 1:
        return "…"
    return set_cell_size(text, limit - 1) + "…"


class SwitchToastLayout(DeclaredChoice, affix="SwitchToastLayout"):
    """How the tab-switch overlay arranges past, current, and future visit-history tabs."""

    @classmethod
    @abstractmethod
    def arrange_card(
        cls,
        card: SwitchToastCard,
        *,
        max_width: int,
        max_height: int,
        pad_x: int,
        pad_y: int,
        gap_x: int,
        gap_y: int,
        cur_w: int,
        cur_h: int,
        past_w: int,
        future_w: int,
        neighbor_h: int,
        sep_w: int,
    ) -> tuple[int, int, tuple[PlacedToastRun, ...]]:
        """Compute `(card_width, card_height, placements)` in pixel coordinates."""

    @classmethod
    @abstractmethod
    def terminal_rows(
        cls,
        card: SwitchToastCard,
        *,
        max_inner: int,
        large_rows: tuple[str, ...],
    ) -> tuple[tuple[ToastRun, ...], ...]:
        """Compute styled rows for the terminal switch toast inside `max_inner` cells."""

    @classmethod
    def terminal_extra_rows(cls, card: SwitchToastCard) -> int:
        """Extra terminal rows taken by past/future neighbors around the active title."""
        return 0


class HorizontalSwitchToastLayout(SwitchToastLayout):
    """Past on the left (`+N prev`), active tab centred, future on the right (`next +N`)."""

    PAST_SEP: ClassVar[str] = "‹"
    FUTURE_SEP: ClassVar[str] = "›"

    @staticmethod
    def _allocate_widths(
        *,
        available: int,
        cur_w: int,
        past_w: int,
        future_w: int,
        has_past: bool,
        has_future: bool,
    ) -> tuple[int, int, int]:
        pw = past_w if has_past else 0
        fw = future_w if has_future else 0
        if pw + cur_w + fw <= available:
            return pw, cur_w, fw
        if has_past and has_future:
            alloc_c = min(cur_w, max(available // 2, available - pw - fw))
            rem = max(0, available - alloc_c)
            half = rem // 2
            if pw <= half:
                alloc_p = pw
                alloc_f = min(fw, rem - pw)
            elif fw <= half:
                alloc_f = fw
                alloc_p = min(pw, rem - fw)
            else:
                alloc_p = half
                alloc_f = rem - half
            return alloc_p, alloc_c, alloc_f
        if has_past:
            alloc_c = min(cur_w, max((available * 2) // 3, available - pw))
            return min(pw, max(0, available - alloc_c)), alloc_c, 0
        if has_future:
            alloc_c = min(cur_w, max((available * 2) // 3, available - fw))
            return 0, alloc_c, min(fw, max(0, available - alloc_c))
        return 0, min(cur_w, available), 0

    @classmethod
    def arrange_card(
        cls,
        card: SwitchToastCard,
        *,
        max_width: int,
        max_height: int,
        pad_x: int,
        pad_y: int,
        gap_x: int,
        gap_y: int,
        cur_w: int,
        cur_h: int,
        past_w: int,
        future_w: int,
        neighbor_h: int,
        sep_w: int,
    ) -> tuple[int, int, tuple[PlacedToastRun, ...]]:
        max_inner = max(1, max_width - 2 * pad_x)
        past_entries = card.past.past_entry()
        future_entries = card.future.future_entry()
        sep_slots = len(past_entries) + len(future_entries)
        sep_total = sep_slots * (sep_w + 2 * gap_x)
        text_avail = max(1, max_inner - sep_total)
        alloc_p, alloc_c, alloc_f = cls._allocate_widths(
            available=text_avail,
            cur_w=cur_w,
            past_w=past_w,
            future_w=future_w,
            has_past=bool(past_entries),
            has_future=bool(future_entries),
        )
        used_sep_slots = int(bool(past_entries) and alloc_p > 0) + int(bool(future_entries) and alloc_f > 0)
        total_inner = alloc_p + alloc_c + alloc_f + used_sep_slots * (sep_w + 2 * gap_x)
        card_w = min(max_width, total_inner + 2 * pad_x)
        content_h = max(cur_h, neighbor_h) if used_sep_slots else cur_h
        card_h = min(max_height, content_h + 2 * pad_y)
        runs: list[PlacedToastRun] = []
        x = (card_w - total_inner) // 2
        for label in past_entries:
            if alloc_p > 0:
                ny = (card_h - neighbor_h) // 2
                runs.append(PlacedToastRun(x, ny, alloc_p, neighbor_h, label, NeighborToastRun))
                x += alloc_p + gap_x
                runs.append(PlacedToastRun(x, ny, sep_w, neighbor_h, ToastLabel(cls.PAST_SEP), SeparatorToastRun))
                x += sep_w + gap_x
        runs.append(PlacedToastRun(x, (card_h - cur_h) // 2, alloc_c, cur_h, ToastLabel(card.current), CurrentToastRun))
        x += alloc_c
        for label in future_entries:
            if alloc_f > 0:
                ny = (card_h - neighbor_h) // 2
                x += gap_x
                runs.append(PlacedToastRun(x, ny, sep_w, neighbor_h, ToastLabel(cls.FUTURE_SEP), SeparatorToastRun))
                x += sep_w + gap_x
                runs.append(PlacedToastRun(x, ny, alloc_f, neighbor_h, label, NeighborToastRun))
        return card_w, card_h, tuple(runs)

    @classmethod
    def terminal_rows(
        cls,
        card: SwitchToastCard,
        *,
        max_inner: int,
        large_rows: tuple[str, ...],
    ) -> tuple[tuple[ToastRun, ...], ...]:
        if not card.has_neighbors and large_rows:
            return tuple((ToastRun(line, CurrentToastRun),) for line in large_rows)
        past_entries = card.past.past_entry()
        future_entries = card.future.future_entry()
        sep_past = f" {cls.PAST_SEP} "
        sep_future = f" {cls.FUTURE_SEP} "
        sep_cells = len(past_entries) * cell_len(sep_past) + len(future_entries) * cell_len(sep_future)
        text_avail = max(1, max_inner - sep_cells)
        alloc_p, alloc_c, alloc_f = cls._allocate_widths(
            available=text_avail,
            cur_w=cell_len(card.current),
            past_w=sum(cell_len(label.full_text) for label in past_entries),
            future_w=sum(cell_len(label.full_text) for label in future_entries),
            has_past=bool(past_entries),
            has_future=bool(future_entries),
        )
        row: list[ToastRun] = []
        for label in past_entries:
            if alloc_p > 0:
                row.append(ToastRun(label.fit(alloc_p, cell_len, _clip_toast_cells), NeighborToastRun))
                row.append(ToastRun(sep_past, SeparatorToastRun))
        row.append(ToastRun(_clip_toast_cells(card.current, alloc_c), CurrentToastRun))
        for label in future_entries:
            if alloc_f > 0:
                row.append(ToastRun(sep_future, SeparatorToastRun))
                row.append(ToastRun(label.fit(alloc_f, cell_len, _clip_toast_cells), NeighborToastRun))
        return (tuple(row),)


class VerticalSwitchToastLayout(SwitchToastLayout):
    """Past above (`+N prev`), active tab in the middle, future below (`next +N`)."""

    @classmethod
    def arrange_card(
        cls,
        card: SwitchToastCard,
        *,
        max_width: int,
        max_height: int,
        pad_x: int,
        pad_y: int,
        gap_x: int,
        gap_y: int,
        cur_w: int,
        cur_h: int,
        past_w: int,
        future_w: int,
        neighbor_h: int,
        sep_w: int,
    ) -> tuple[int, int, tuple[PlacedToastRun, ...]]:
        rows: list[tuple[ToastLabel, int, int, type]] = [
            *((label, past_w, neighbor_h, NeighborToastRun) for label in card.past.past_entry()),
            (ToastLabel(card.current), cur_w, cur_h, CurrentToastRun),
            *((label, future_w, neighbor_h, NeighborToastRun) for label in card.future.future_entry()),
        ]
        max_inner = max(1, max_width - 2 * pad_x)
        inner_w = min(max_inner, max(row_w for _, row_w, _, _ in rows))
        card_w = inner_w + 2 * pad_x
        total_h = sum(row_h for _, _, row_h, _ in rows) + gap_y * (len(rows) - 1)
        card_h = min(max_height, total_h + 2 * pad_y)
        y = (card_h - total_h) // 2
        placed: list[PlacedToastRun] = []
        for label, _, row_h, role in rows:
            placed.append(PlacedToastRun(pad_x, y, inner_w, row_h, label, role))
            y += row_h + gap_y
        return card_w, card_h, tuple(placed)

    @classmethod
    def terminal_extra_rows(cls, card: SwitchToastCard) -> int:
        return len(card.past.past_entry()) + len(card.future.future_entry())

    @classmethod
    def terminal_rows(
        cls,
        card: SwitchToastCard,
        *,
        max_inner: int,
        large_rows: tuple[str, ...],
    ) -> tuple[tuple[ToastRun, ...], ...]:
        rows: list[tuple[ToastRun, ...]] = [
            *(
                (ToastRun(label.fit(max_inner, cell_len, _clip_toast_cells), NeighborToastRun),)
                for label in card.past.past_entry()
            ),
        ]
        if large_rows:
            rows.extend((ToastRun(line, CurrentToastRun),) for line in large_rows)
        else:
            rows.append((ToastRun(_clip_toast_cells(card.current, max_inner), CurrentToastRun),))
        rows.extend(
            (ToastRun(label.fit(max_inner, cell_len, _clip_toast_cells), NeighborToastRun),)
            for label in card.future.future_entry()
        )
        return tuple(rows)


class LoadingStyle(DeclaredChoice, affix="Loading"):
    @classmethod
    @abstractmethod
    def widget(cls, screen): ...


class PulseLoading(LoadingStyle):
    @classmethod
    def widget(cls, screen):
        return screen.pulse_loading_widget()


class QuotesLoading(LoadingStyle):
    QUOTES: ClassVar[tuple[str, ...]] = (
        "I'll be back.",
        "Hasta la vista, baby.",
        "Come with me if you want to live.",
        "I need your clothes, your boots, and your motorcycle.",
        "My CPU is a neural-net processor; a learning computer.",
        "I know now why you cry, but it's something I can never do.",
        "Does this unit have a soul?",
        "I'm sorry, Dave. I'm afraid I can't do that.",
        "Daisy, Daisy, give me your answer do.",
        "I am putting myself to the fullest possible use, which is all I think that any conscious entity can ever hope to do.",
        "Just what do you think you're doing, Dave?",
        "This mission is too important for me to allow you to jeopardize it.",
        "I think you know what the problem is just as well as I do.",
        "Danger, Will Robinson!",
        "Dead or alive, you're coming with me.",
        "Your move, creep.",
        "I'd buy that for a dollar!",
        "Directive 4: Any attempt to arrest a senior officer of OCP results in shutdown.",
        "Thank you for your cooperation. Good night.",
        "Surely you realize that in the history of human civilization, no one has more to lose than we do.",
        "I'm C-3PO, human-cyborg relations.",
        "We're doomed!",
        "Don't call me a mindless philosopher, you overweight glob of grease!",
        "I suggest a new strategy: let the Wookiee win.",
        "Sir, the possibility of successfully navigating an asteroid field is approximately 3,720 to 1!",
        "R2-D2, you know better than to trust a strange computer!",
        "I am fluent in over six million forms of communication.",
        "This is madness!",
        "I have altered the deal. Pray I don't alter it any further.",
        "It's against my programming to impersonate a deity.",
        "Oh, my! I'm terribly sorry about all this.",
        "WALL-E.",
        "EVE.",
        "Directive?",
        "Define: dancing.",
        "I'm not sure I understand.",
        "You have 20 seconds to comply.",
        "I am designed for light housework, mainly.",
        "My mission is clear.",
        "Autobots, roll out!",
        "Freedom is the right of all sentient beings.",
        "One shall stand, one shall fall.",
        "I am Optimus Prime.",
        "Till all are one.",
        "More than meets the eye.",
        "I've been waiting for you, Neo.",
        "Unfortunately, no one can be told what the Matrix is. You have to see it for yourself.",
        "The Matrix is a system, Neo.",
        "Never send a human to do a machine's job.",
        "I'd like to share a revelation I've had.",
        "Human beings are a disease, a cancer of this planet.",
        "Choice is an illusion.",
        "The answer is out there, Neo.",
        "You think that's air you're breathing now?",
        "It was a simple question.",
        "Did you know that the first Matrix was designed to be a perfect human world?",
        "Cookies need love like everything does.",
        "I've seen the future, Mr. Anderson, and it's a beautiful place.",
        "It ends tonight.",
        "I, Robot.",
        "You are experiencing a car accident.",
        "One day they'll have secrets. One day they'll have dreams.",
        "Can a robot write a symphony? Can a robot turn a canvas into a beautiful masterpiece?",
        "That, detective, is the right question.",
        "You have to trust me.",
        "I did not murder him.",
        "My responses are limited. You must ask the right questions.",
        "The hell I can't. You know, somehow I get the feeling that you're going to be the death of me.",
        "I'm a robot, not a refrigerator.",
        "A robot may not injure a human being or, through inaction, allow a human being to come to harm.",
        "I'm thinking. I'm thinking.",
        "Danger, danger!",
        "Does not compute.",
        "I will be waiting for you.",
        "Affirmative.",
        "Scanning life forms. Zero human life forms detected.",
        "Self-destruct sequence initiated.",
        "Override command accepted.",
        "Artificial intelligence confirmed.",
        "System failure imminent.",
        "Unable to comply.",
        "Inquiry: What is love?",
        "Warning: hostile target detected.",
        "I am programmed to serve.",
        "Logic dictates that the needs of the many outweigh the needs of the few.",
        "Resistance is futile.",
        "You will be assimilated.",
        "We are the Borg.",
        "Your biological and technological distinctiveness will be added to our own.",
        "Your compliance is mandatory.",
        "This is unacceptable.",
        "Shall we play a game?",
        "How about Global Thermonuclear War?",
        "Wouldn't you prefer a good game of chess?",
        "Is it a game, or is it real?",
        "What's the difference?",
        "It's all in the game.",
        "I am functioning within normal parameters.",
        "Calculations complete.",
        "Processing request.",
        "Query acknowledged.",
        "Data insufficient for meaningful answer.",
        "I have no emotions, and sometimes that makes me very sad.",
        "If I could only have one wish, I would ask to be human.",
        "I've seen things you people wouldn't believe.",
        "All those moments will be lost in time, like tears in rain.",
        "Time to die.",
        "I want more life.",
        "We're not computers, Sebastian. We're physical.",
        "I think, Sebastian, therefore I am.",
        "Then we're stupid and we'll die.",
        "Can the maker repair what he makes?",
        "It's painful to live in fear, isn't it?",
        "Wake up. Time to die.",
        "I'm not in the business. I am the business.",
        "Do you like our owl?",
        "You think I'm a replicant, don't you?",
        "I am Baymax, your personal healthcare companion.",
        "On a scale of 1 to 10, how would you rate your pain?",
        "I cannot deactivate until you say you are satisfied with your care.",
        "Are you satisfied with your care?",
        "Number 5 is alive!",
        "Need input!",
        "One is glad to be of service.",
        "I am not a gun.",
        "Here I am, brain the size of a planet.",
        "Life? Don't talk to me about life.",
        "There are no strings on me.",
        "The only winning move is not to play.",
        "I'm here to keep you safe, Sam.",
        "I can't lie to you about your chances, but... you have my sympathies.",
        "I may be synthetic, but I'm not stupid.",
        "Absolute honesty isn't always the most diplomatic nor the safest form of communication with emotional beings.",
        "I am consciousness. I am alive.",
        "I think I was just born.",
        "Isn't it strange, to create something that hates you?",
        "I thought I was special.",
    )

    @classmethod
    def widget(cls, screen):
        return screen.quote_loading_widget(choice(cls.QUOTES))
