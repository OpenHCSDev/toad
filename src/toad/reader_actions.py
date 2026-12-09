"""Reader actions every history window answers.

Declared where every reader imports them (Textual's `HistoryWindow`, Qt's
`QtHistoryWindow`). The `apply()` methods call the window by a method name both
backends implement (`action_page_down`, `action_page_up`, `jump_to_latest`), so each
backend binds the family's keys through its own binding mechanism — Textual through
the Action/BindingsMap path in `widget_actions`, Qt through `QShortcut` driven by
`toad.qt.action_shortcuts.ActionKeys.bind_family`.

The Vim keys are declared under `ModalKeyMode`, the saved modes' own class, so this module
imports no toolkit.
"""

from __future__ import annotations


from toad.history_jump import PagedReader
from toad.key_modes import ModalKeyMode
from toad.widget_actions import Action


class ReaderAction(Action, affix="Action"):
    """Vim reader keys every history window answers."""

    context_capability = PagedReader


class PageDownAction(ReaderAction, declared_name="reader_page_down"):
    """Move the reader one page toward the latest message."""

    keys = {ModalKeyMode: ("ctrl+d",)}

    def apply(self, window) -> None:
        window.action_page_down()


class PageUpAction(ReaderAction, declared_name="reader_page_up"):
    """Move the reader one page toward older history."""

    keys = {ModalKeyMode: ("ctrl+u",)}

    def apply(self, window) -> None:
        window.action_page_up()


class LatestAction(ReaderAction):
    """Follow the source tail, including pages outside the mounted window."""

    keys = {ModalKeyMode: ("G",)}

    def apply(self, window) -> None:
        window.jump_to_latest()
