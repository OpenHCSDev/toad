"""Textual full-text message search screen over the shared ``MessageSearchView`` owner."""

from __future__ import annotations

from agent_comms.messaging.message_search_wire import MessageSearchHit, MessageSearchResult
from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from toad.client.message_search import MessageSearchView
from toad.screens.modal import CenteredScreen, DismissibleScreen, ModalPanel, ShadedScreen


class MessageSearchScreen(
    MessageSearchView, ShadedScreen, CenteredScreen, DismissibleScreen, ModalScreen[None]
):
    """Modal full-text message search across bus conversations for Textual."""

    def __init__(self) -> None:
        super().__init__()
        self.init_message_search("#any")
        self._shown_hits: list[MessageSearchHit] = []

    def compose(self) -> ComposeResult:
        with ModalPanel():
            with Vertical():
                yield Input(placeholder="Search messages across channels and DMs…", id="msg-search-input")
                yield OptionList(id="msg-search-results")
                yield Static("Type a query and press Enter · Esc close", id="msg-search-status")

    def on_mount(self) -> None:
        self.query_one("#msg-search-input", Input).focus()

    def _core(self) -> object | None:
        current = self.app.coordination_access.open_current()
        return current.core if current is not None else None

    @on(Input.Submitted, "#msg-search-input")
    def _on_submitted(self, event: Input.Submitted) -> None:
        self.run_worker(
            self.execute_search(event.value, self._core, self.app.preparation.run_thread),
            exclusive=True,
            group="message-search",
        )

    @on(OptionList.OptionSelected, "#msg-search-results")
    def _on_hit_selected(self, event: OptionList.OptionSelected) -> None:
        idx = event.option_index
        if 0 <= idx < len(self._shown_hits):
            hit = self._shown_hits[idx]
            self.dismiss(None)
            self.invoke_hit_navigation(self.app, hit)

    def present_search_results(self, result: MessageSearchResult) -> None:
        options = self.query_one("#msg-search-results", OptionList)
        options.clear_options()
        self._shown_hits = list(result.hits)
        for hit in result.hits:
            options.add_option(Option(self.format_hit_row(hit)))
        self.query_one("#msg-search-status", Static).update(
            f"{len(result.hits)} matches (scanned {result.scanned} recent messages)"
        )

    def present_search_error(self, message: str) -> None:
        self.query_one("#msg-search-status", Static).update(message)
