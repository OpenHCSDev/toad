"""Page-owned live readers inside Textual's existing prepared message rows."""

from __future__ import annotations

from agent_comms.team.team_hud import TeamBoardCut
from agent_comms.ui_model.surface_providers.run_output import RunOutputProvider
from agent_comms.ui_model.surface_providers.team_board import TeamBoardProvider
from agent_comms.ui_model.team_board_surface import TeamBoardCutSurface
from live_surfaces.subscriptions import SurfaceReaderScope
from live_surfaces.surface import TextSurface
from metaclass_registry.mro_dispatch import handles
from rich.segment import Segment
from rich.style import Style

from toad.client.fragment_parts import FragmentKey
from toad.client.message_surfaces import (
    MessageRunOutputReader,
    MessageSurfaceReader,
    MessageTeamBoardReader,
)
from toad.client.subscribers import CallbackSubscription, CoreObserverDispatch
from toad.client.view_settings import ViewSettingsOwner
from toad.core.projection import MroProjection
from toad.core_event_carrier import CoreEventMessage
from toad.settings_scope import SettingsReader
from toad.widgets.rich_line_renderer import PreparedLines, Row
from toad.widgets.transcript_lines import BlockLines


class SurfaceRowsHost(SettingsReader):
    """The native page supplies its configuration, publication pump and row updates."""

    is_attached: bool
    is_leaving: bool

    def schedule_surface_publication(self, receiver: CoreObserverDispatch,
                                     publication: CoreEventMessage) -> bool:
        raise NotImplementedError

    def surface_rows_changed(self, binding: TuiSurfaceRows, block: int) -> None:
        raise NotImplementedError


class TuiCoreObserver(CoreObserverDispatch):
    """Consume on the page's native pump with the original reader as receiver."""

    binding: TuiSurfaceRows

    def post_core_event(self, event, subscription) -> bool:
        return self.binding.host.schedule_surface_publication(
            self, CoreEventMessage(event, subscription),
        )

    def post_core_callback(self, event, subscription: CallbackSubscription) -> bool:
        return self.binding.host.schedule_surface_publication(
            self, CoreEventMessage(event, subscription, subscription.consume),
        )


class TuiSurfaceObject(MessageSurfaceReader):
    """One non-widget reader; only its bounded visible rows become new snapshots."""

    def __init__(self, binding: TuiSurfaceRows, surface: TextSurface, block: int,
                 *, scope: ViewSettingsOwner) -> None:
        self.binding, self.surface, self.block = binding, surface, block
        self._row_cache: dict[tuple, Row] = {}
        super().__init__(scope=scope)

    @property
    def is_attached(self) -> bool:
        return self.binding.host.is_attached

    @property
    def is_leaving(self) -> bool:
        return self.binding.host.is_leaving

    def repaint_all(self) -> None:
        self.binding.host.surface_rows_changed(self.binding, self.block)

    def repaint_rows(self, start: int, stop: int) -> None:
        if start < self.first_row + self.visible_rows and stop > self.first_row:
            self.repaint_all()

    def snapshot(self) -> PreparedLines:
        width, console = self.binding.source.width, self.binding.source.renderer.console
        rows, cache = [], {}
        for index in range(self.first_row, self.first_row + self.visible_rows):
            row = self.surface.row(index)
            key = (index, row.line_number, row.line_updates, row.fold_updates,
                   row.offset, row.cursor_column, row.padding_style, width)
            held = self._row_cache.get(key)
            if held is None:
                held = tuple(Segment.adjust_line_length(
                    list(row.content.render(console)), width, style=row.padding_style, pad=True,
                ))
                if row.cursor_column is not None and 0 <= row.cursor_column < width:
                    before, cursor, after = Segment.divide(
                        held, (row.cursor_column, row.cursor_column + 1, width),
                    )
                    held = (*before, *Segment.apply_style(cursor, Style(reverse=True)), *after)
            cache[key] = held
            rows.append(held)
        self._row_cache = cache
        return PreparedLines(width, tuple(rows))

    def retire(self) -> None:
        self._row_cache.clear()


class TuiRunOutputObject(MessageRunOutputReader, TuiSurfaceObject):
    """The shared output reader painted by a page instead of a document."""


class TuiTeamBoardObject(MessageTeamBoardReader, TuiCoreObserver, TuiSurfaceObject):
    """The shared board reader delivered through the owning native page."""


class BoundMessageRows(BlockLines):
    """The page replaces equal-height child snapshots without rebuilding static strips."""

    prepared_blocks: list[PreparedLines]

    def __init__(self, binding: TuiSurfaceRows) -> None:
        source = binding.source
        super().__init__(source.width, source.preparation, source.renderer)
        self.binding = binding
        self.prepared_blocks = list(source.prepared_blocks)
        for block in binding.readers:
            self.prepared_blocks[block] = binding.snapshot(block)

    @property
    def content_width(self) -> int:
        return max(self.width, self.binding.source.content_width)

    def update_surface_block(self, binding: TuiSurfaceRows, block: int) -> bool:
        """Different geometry waits for layout; equal geometry repaints its existing box."""
        if binding is not self.binding:
            return False
        snapshot = self.binding.snapshot(block)
        if snapshot.height != self.prepared_blocks[block].height:
            return False
        self.prepared_blocks[block] = snapshot
        return True


class TuiSurfaceRows(SurfaceReaderScope[TuiSurfaceObject], MroProjection[TuiSurfaceObject]):
    """A measured message owns its readers; the fragment retains only immutable source."""

    def __init__(self, host: SurfaceRowsHost, key: FragmentKey, source: BlockLines) -> None:
        self.host, self.key, self.source = host, key, source
        self.readers = {
            index: tuple(self.project_value(provider, index) for provider in providers)
            for index, providers in source.preparation.surface_slots
        }

    @handles(RunOutputProvider)
    def run_output(self, provider: RunOutputProvider, block: int) -> TuiSurfaceObject:
        scope = self.host.configuration_scope
        surface = provider.open(scope.app.project_dir, width=self.source.width,
                                padding_style=Style.null())
        return TuiRunOutputObject(self, surface, block, scope=scope, provider=provider)

    @handles(TeamBoardProvider)
    def team_board(self, provider: TeamBoardProvider, block: int) -> TuiSurfaceObject:
        surface = TeamBoardCutSurface(TeamBoardCut(), width=self.source.width,
                                      padding_style=Style.null())
        reader = TuiTeamBoardObject(self, surface, block, scope=self.host.configuration_scope,
                                   provider=provider)
        surface.subscribe(reader)
        self.track_surface_reader(surface, reader)
        return reader

    def snapshot(self, block: int) -> PreparedLines:
        return PreparedLines(
            self.source.width,
            tuple(row for reader in self.readers[block] for row in reader.snapshot()),
        )

    def matches(self, source: BlockLines) -> bool:
        return (self.source.width == source.width
                and self.source.preparation.surface_slots == source.preparation.surface_slots)

    def wrap(self, source: BlockLines) -> BoundMessageRows:
        self.source = source
        return BoundMessageRows(self)

    def close(self) -> None:
        for readers in self.readers.values():
            for reader in readers:
                reader.retire()
        self.release_surface_readers()
        self.readers.clear()

    def scroll(self, block: int, delta: float) -> bool:
        return any(reader.scroll_rows(delta) for reader in self.readers.get(block, ()))
