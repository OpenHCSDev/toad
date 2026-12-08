"""Declaration-owned widget membership without replacing the native metaclass."""
from __future__ import annotations

from inspect import isabstract
from typing import Self

from formbridge.forms.declared_fields import DeclaredViews


class DeclaredWidget(DeclaredViews):
    """Cooperative widget families derive concrete members from their inheritance tree;
    the message-pump metaclass decides which are abstract, so membership filters at read time."""

    @classmethod
    def members(cls) -> tuple[type[Self], ...]:
        return tuple(
            dict.fromkeys(
                member
                for member in super().members()
                if member is not DeclaredWidget and not isabstract(member)
            )
        )
