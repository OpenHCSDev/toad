"""How the reader drives this frontend, and what a menu row shows because of it.

A terminal is driven by keys, so its menu rows show each command's keys. A phone is driven by
touch: a key column there says nothing the reader can use, crowds the row, and a row must be
tall enough to tap. The frontend declares its modality; a menu asks it, never the window size.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar


class InputModality(ABC):
    """How the reader drives the frontend."""

    #: The least height a tappable row has, in device-independent pixels (0: its text's).
    row_height: ClassVar[int]
    #: Rows reserved for the horizontal tab-strip scrollbar when overflowing (1 on desktop, 0 on touch).
    tab_scrollbar_cells: ClassVar[int]
    #: Extra horizontal hit margin around painted inline pills, in px (4 on desktop, 8 on touch).
    pill_hit_margin: ClassVar[int] = 4
    #: Whether pointer hover highlights exist (True with mouse/keyboard; False on touch screens
    #: where Qt's synthesized pointer stays at the last tap point and sticks `:hover` forever).
    hover_highlights: ClassVar[bool]

    @classmethod
    @abstractmethod
    def resolved_row_height(cls, touch_height: int) -> int:
        """Minimum row height for this modality, honoring ``touch_height`` on touch screens."""

    @classmethod
    def hover_rule(cls, rule: str) -> str:
        """Emit a QSS `:hover` rule only when this modality actually has a hovering pointer."""
        return rule

    @classmethod
    def hover_or_pressed(cls, selector: str, body: str) -> str:
        """Style `:hover, :pressed` on pointer devices and `:pressed` alone on touch screens."""
        return f'{selector}:hover, {selector}:pressed {{ {body} }}'

    @classmethod
    @abstractmethod
    def menu_keys(cls, keys: str) -> str:
        """The key column a menu row shows for a command bound to `keys`."""

    @classmethod
    @abstractmethod
    def row_text(cls, label: str, description: str) -> str:
        """Primary line of a menu row: label plus inline description when kept inline."""

    @classmethod
    @abstractmethod
    def row_subtext(cls, description: str) -> str:
        """Secondary line under a menu row's label when the description sits below it."""


class KeyboardInput(InputModality):
    """Driven by keys: rows show the keys that run them."""

    row_height = 0
    tab_scrollbar_cells = 1
    hover_highlights = True

    @classmethod
    def resolved_row_height(cls, touch_height: int) -> int:
        del touch_height
        return 0

    @classmethod
    def menu_keys(cls, keys: str) -> str:
        return keys

    @classmethod
    def row_text(cls, label: str, description: str) -> str:
        del description
        return label

    @classmethod
    def row_subtext(cls, description: str) -> str:
        return ""


class TouchInput(InputModality):
    """Driven by touch: no key column; compact tappable rows, the description on its own
    line under the label."""

    row_height = 34
    pill_hit_margin = 8
    tab_scrollbar_cells = 0
    hover_highlights = False

    @classmethod
    def resolved_row_height(cls, touch_height: int) -> int:
        return touch_height

    @classmethod
    def menu_keys(cls, keys: str) -> str:
        return ""

    @classmethod
    def row_text(cls, label: str, description: str) -> str:
        return label

    @classmethod
    def row_subtext(cls, description: str) -> str:
        return description

    @classmethod
    def hover_or_pressed(cls, selector: str, body: str) -> str:
        return f'{selector}:pressed {{ {body} }}'

    @classmethod
    def hover_rule(cls, rule: str) -> str:
        return ''
