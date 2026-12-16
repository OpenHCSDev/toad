"""Cell geometry every frontend shares: points, sizes, rectangles and the room around them.

Shared layout (where sidebars sit, what a drag moves) answers in these values; a frontend reads
their fields into its own types, Textual's geometry or Qt's rectangles, at its edge.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class Point:
    """A column and a row, in cells."""

    x: int = 0
    y: int = 0


class Offset(Point):
    """A point, or the distance between two, which points add and subtract."""

    def __add__(self, other: Point) -> Offset:
        return Offset(self.x + other.x, self.y + other.y)

    def __sub__(self, other: Point) -> Offset:
        return Offset(self.x - other.x, self.y - other.y)


@dataclass(frozen=True)
class Size:
    """A width and a height, in cells."""

    width: int = 0
    height: int = 0


@dataclass(frozen=True)
class Region(Size, Point):
    """A rectangle: its top-left corner and its size."""

    @property
    def right(self) -> int:
        """The first column past its right edge."""
        return self.x + self.width

    @property
    def bottom(self) -> int:
        """The first row past its bottom edge."""
        return self.y + self.height

    def shrink(self, margin: Spacing) -> Region:
        """This rectangle less ``margin`` on each side, never narrower than nothing."""
        return Region(self.x + margin.left, self.y + margin.top,
                      max(0, self.width - margin.width), max(0, self.height - margin.height))


@dataclass(frozen=True, slots=True)
class Spacing:
    """Room on each side of something, clockwise from the top; a frontend's styles take it as
    the four-number padding or margin they already read."""

    top: int = 0
    right: int = 0
    bottom: int = 0
    left: int = 0

    def __iter__(self) -> Iterator[int]:
        return iter((self.top, self.right, self.bottom, self.left))

    @property
    def width(self) -> int:
        """The room it takes across: left and right together."""
        return self.left + self.right

    @property
    def height(self) -> int:
        """The room it takes down: top and bottom together."""
        return self.top + self.bottom

    def __add__(self, other: Spacing | tuple[int, int, int, int]) -> Spacing:
        top, right, bottom, left = other
        return Spacing(self.top + top, self.right + right, self.bottom + bottom, self.left + left)
