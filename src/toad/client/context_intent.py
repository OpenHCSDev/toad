"""Toolkit-neutral context tree intent.

Both the Textual `ContextExplorer` (`widgets/context_explorer.py`) and the Qt
`QtContextExplorer` (`qt/context_panel.py`) reach into the same per-thread intent
store (detail selection, disclosure set, query, page cursor) so the user's
inspection survives a widget retirement on either frontend, and so neither
frontend hand-rolls its own copy of "what context is selected".

`ContextTreeIntent` is the per-thread state. `_intents: dict[SessionIdentity,
ContextTreeIntent]` is the panel-level store that outlives widget instances.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from agent_comms.cli_support.cli_failures import CLI_FAILURES
from agent_comms.coordination.errors import Refused

from agent_comms.execution.context_store import LATEST_CONTEXT, ContextManifestCursor
from toad.client.panel_source import PanelSource
from toad.core.context_inspection import (
    DetachedInspection,
    HoldingInspection,
    InspectionState,
)
from toad.core.context_nodes import ContextNode
from toad.thread_identity import SessionIdentity


@dataclass
class ContextTreeIntent:
    """Detail selection and initial disclosures survive widget retirement.

    The mounted Tree owns navigation; selected is the detail source, not its cursor.
    """

    expanded: set[str] = field(default_factory=set)
    selected: ContextNode | None = None
    query: str = ""
    cursor: ContextManifestCursor = LATEST_CONTEXT

    def select_page(self, cursor: ContextManifestCursor) -> None:
        self.cursor = cursor
        self.selected = None

    def search_current(self, query: str, selected) -> bool:
        return self.query == query and self.selected is selected

    def rebind(self, original: ContextNode, model: ContextNode) -> None:
        if self.selected is original:
            self.selected = model

    def selected_key(self) -> str | None:
        return None if self.selected is None else self.selected.key

    def search_description(self) -> str:
        return "Current public context" if self.selected is None else self.selected.search_description()

    def select(self, node: ContextNode) -> None:
        self.selected = node


class ContextInspectionReader(PanelSource):
    """The context explorer's reading state, as both frontends hold it: Textual's
    `ContextExplorer` and Qt's `QtContextExplorer` inherit this. It keeps the per-thread
    intents store, the current `InspectionState`, and each step a read moves that state
    through; the frontend owns only when it reads and how it draws."""

    def start_inspection(self, intents: dict[SessionIdentity, ContextTreeIntent]) -> None:
        """Each frontend's constructor calls this once beside its widget's own."""
        self._intents = intents
        self.state: InspectionState = DetachedInspection()

    @property
    def intent(self) -> ContextTreeIntent:
        """The viewed thread's intent, kept across widget retirements."""
        return self._intents.setdefault(self.thread_identity, ContextTreeIntent())

    def inspect_identity(self, identity: SessionIdentity) -> None:
        """A new thread starts its own inspection."""
        self.state = InspectionState.for_identity(identity)

    def observe_revision(self, revision) -> InspectionState:
        """Mark the coordination revision this read observes; returns the state before it."""
        previous = self.state
        self.state = previous.observe(revision)
        return previous

    async def acquire_inspection(self, observed, revision, identity):
        """Read the inspection at the intent's page cursor."""
        return await self.state.acquire(observed, revision, identity, cursor=self.intent.cursor)

    def receive_inspection(self, acquired) -> None:
        self.state = self.state.receive_inspection(acquired)

    async def refresh_inspection_owner(
        self, access, preparation, identity, *, force: bool = False
    ) -> None:
        """Read and apply one context inspection for ``identity`` if still current."""
        observed = await self.observed_source(access, preparation, identity.root_path)
        if observed is None or not self.still_reading_identity(identity):
            return
        previous = self.observe_revision(access.revision)
        acquired = await self.acquire_inspection(observed, access.revision, identity)
        if not self.still_reading_identity(identity):
            return
        self.receive_inspection(acquired)
        self.set_status_text(self.state.status)
        if (current := self.state.held()) is not None:
            self._inspection_acquired(previous, current, force)

    def still_reading_identity(self, identity: SessionIdentity) -> bool:
        """Whether this panel is still viewing `identity` when an async read finishes."""
        return self.thread_identity == identity

    def set_page_controls(self, *, older: bool, newer: bool) -> None:
        raise NotImplementedError

    def set_status_text(self, text: str) -> None:
        raise NotImplementedError

    def present_inspection(self, holding: HoldingInspection) -> None:
        if self.intent.query:
            self.start_search(holding, self.intent.query)
            return
        self.cancel_search_work()
        self.start_groups_presentation(holding)

    def present_results(self) -> None:
        if (held := self.state.held()) is not None:
            self.present_inspection(held)

    def start_search(self, captured: HoldingInspection, query: str) -> None:
        raise NotImplementedError

    def cancel_search_work(self) -> None:
        raise NotImplementedError

    def start_groups_presentation(self, captured: HoldingInspection) -> None:
        raise NotImplementedError

    def show_context_groups(
        self, groups: tuple[tuple[str, tuple[ContextNode, ...], bool], ...]
    ) -> None:
        raise NotImplementedError

    def show_search_results(
        self, matches: tuple[ContextNode, ...], description: str, query: str
    ) -> None:
        raise NotImplementedError

    def accepts_unfiltered(self, captured: HoldingInspection) -> bool:
        return (
            self.still_reading_identity(captured.thread_identity)
            and self.state.presentation_current(captured)
            and not self.intent.query
        )

    def accepts_search(
        self, captured: HoldingInspection, query: str, selected: ContextNode | None
    ) -> bool:
        return (
            self.still_reading_identity(captured.thread_identity)
            and self.state.presentation_current(captured)
            and self.intent.search_current(query, selected)
        )

    async def run_groups_presentation(self, captured: HoldingInspection, run_off_thread) -> None:
        groups = await run_off_thread(captured.groups)
        if self.accepts_unfiltered(captured):
            self.show_context_groups(groups)

    async def run_search(self, captured: HoldingInspection, query: str) -> None:
        selected = self.intent.selected
        description = self.intent.search_description()
        self.set_status_text("Searching original public context…")
        matches = await captured.find(query, selected)
        if not self.accepts_search(captured, query, selected):
            return
        self.show_search_results(matches, description, query)
        self.set_status_text(f"{len(matches)} matching sources · first 100 shown · {description}")

    def native_running(self) -> bool:
        raise NotImplementedError

    def cancel_native_read(self) -> None:
        raise NotImplementedError

    def start_native_read(self, captured: HoldingInspection) -> None:
        raise NotImplementedError

    def cancel_page_work(self) -> None:
        raise NotImplementedError

    def clear_page_display(self, placeholder: str) -> None:
        raise NotImplementedError

    def reload_page(self) -> None:
        raise NotImplementedError

    def older_requests(self) -> None:
        if (current := self.state.held()) is not None:
            self._change_page(current.inspection.page.older)

    def newer_requests(self) -> None:
        if (current := self.state.held()) is not None:
            self._change_page(current.inspection.page.newer)

    def _change_page(self, cursor: ContextManifestCursor) -> None:
        """Destination selection ends the acquired page's lifetime now, not when the
        replacement read finishes. Unacquired inspection states cannot publish old
        groups, searches or native results."""
        self.intent.select_page(cursor)
        self.inspect_identity(self.thread_identity)
        self.cancel_page_work()
        self.set_page_controls(older=False, newer=False)
        self.clear_page_display("Loading recorded request page…")
        self.reload_page()

    def _inspection_acquired(
        self, previous: InspectionState, current: HoldingInspection, force: bool
    ) -> None:
        self.set_page_controls(
            older=current.inspection.page.has_older(),
            newer=current.inspection.page.has_newer(),
        )
        if (previous.inspection_differs(current.inspection) or force) and current.should_present_acquired(previous):
            self.present_inspection(current)
        if previous.needs_native(current.inspection, force):
            source_changed = not previous.same_source(current.inspection)
            if source_changed and self.native_running():
                self.cancel_native_read()
            if force or source_changed or not self.native_running():
                self.set_status_text(current.status)
                current.schedule_native(self)

    async def _run_native_read(self, captured: HoldingInspection) -> None:
        try:
            native = await captured.inspection.native()
        except asyncio.CancelledError:
            raise
        except (*CLI_FAILURES, Refused) as error:
            if self.still_reading_identity(captured.thread_identity):
                self._native_acquired(self.state.native_failed(captured.inspection, error))
        else:
            if self.still_reading_identity(captured.thread_identity):
                self._native_acquired(self.state.with_native(captured.inspection, native))

    def _native_acquired(self, updated: InspectionState) -> None:
        if updated is not self.state:
            self.state = updated
            if (held := updated.held()) is not None:
                self.present_inspection(held)
        self.set_status_text(updated.status)
