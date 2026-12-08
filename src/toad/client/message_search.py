"""Toolkit-neutral full-text message search owner shared by Qt and Textual.

Both Qt's ``QtMessageSearchDialog`` and Textual's ``MessageSearchScreen`` inherit
``MessageSearchView`` so Core's ``CommsSearchMessagesTool`` queries, row formatting,
and jumping to the matched channel or DM conversation live in one place.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import inspect

from agent_comms.messaging.message_search_wire import (
    MessageSearchHit,
    MessageSearchResult,
)
from agent_comms.transport.tools.sidebar import CommsSearchMessagesTool


class MessageSearchView:
    """Shared search query/result state and navigation jump for bus message search."""

    SEARCH_PLACEHOLDER = "Search messages across channels and DMs…"
    SEARCH_IDLE_STATUS = "Type a query and press Enter · Esc close"

    def init_message_search(self, initial_target: str = "#any") -> None:
        self._search_target: str = initial_target or "#any"
        self._hits: tuple[MessageSearchHit, ...] = ()

    @staticmethod
    def active_core(app) -> object | None:
        current = app.coordination_access.open_current()
        return current.core if current is not None else None

    @property
    def search_target(self) -> str:
        return self._search_target

    @property
    def search_hits(self) -> tuple[MessageSearchHit, ...]:
        return self._hits

    def set_search_target(self, target: str) -> None:
        self._search_target = target or "#any"

    def search_request(self, query: str, *, limit: int = 50) -> CommsSearchMessagesTool:
        return CommsSearchMessagesTool(
            query=query,
            target=self._search_target,
            limit=limit,
        )

    @staticmethod
    def format_hit_row(hit: MessageSearchHit) -> str:
        return f"[{hit.target}] {hit.sender}: {hit.snippet}"

    @staticmethod
    def open_hit_target(app, hit: MessageSearchHit) -> object:
        """Open the conversation that owns ``hit`` (channel or direct peer)."""
        if hit.target.startswith("#"):
            from toad.navigation_target import ChannelTarget

            nav = app.workspace_sessions.navigation_owner()
            return ChannelTarget(hit.target).open(nav.navigation_context)
        peer = hit.sender if hit.target in ("user", "") else hit.target
        return app.open_direct_messages(peer.lstrip("@"))

    @staticmethod
    def invoke_hit_navigation(
        app,
        hit: MessageSearchHit,
        schedule: Callable[[object], None] | None = None,
    ) -> None:
        outcome = MessageSearchView.open_hit_target(app, hit)
        if inspect.isawaitable(outcome):
            if schedule is not None:
                schedule(outcome)
            else:
                asyncio.ensure_future(outcome)

    async def execute_search(
        self,
        query: str,
        core_getter: Callable[[], object | None],
        run_thread: Callable,
    ) -> MessageSearchResult | None:
        cleaned = query.strip()
        if not cleaned:
            self._hits = ()
            self.present_search_results(
                MessageSearchResult(query="", target=self._search_target, hits=(), scanned=0)
            )
            return None
        core = core_getter()
        if core is None:
            self.present_search_error("No active bus connection.")
            return None
        try:
            result = await run_thread(core.call, self.search_request(cleaned))
        except Exception as error:
            self.present_search_error(str(error))
            return None
        self._hits = result.hits
        self.present_search_results(result)
        return result

    @staticmethod
    def format_result_summary(result: MessageSearchResult) -> str:
        return f"{len(result.hits)} matches (scanned {result.scanned} recent messages)"

    def present_search_results(self, result: MessageSearchResult) -> None:
        """Prepare formatted rows and summary once, then hand them to the frontend."""
        rows = tuple((hit, self.format_hit_row(hit)) for hit in result.hits)
        self.apply_search_results(rows, self.format_result_summary(result))

    def apply_search_results(
        self,
        rows: tuple[tuple[MessageSearchHit, str], ...],
        summary: str,
    ) -> None:
        """Render formatted search rows and status text in the concrete frontend dialog/screen."""

    def present_search_error(self, message: str) -> None:
        """Surface a search failure in the concrete frontend dialog/screen."""
