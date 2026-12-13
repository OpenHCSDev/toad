"""Cross-process Qt history row HTML rendering declarations and worker batch tasks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from agent_comms.messaging.surface_provider import CommsSurfaceProvider
from PySide6.QtGui import QTextCharFormat, QTextCursor, QTextDocument
from pyqt_reactive.widgets.virtual_rows import HtmlRow, RowFormatting
from toad.client.line_blocks import BlockPreparation, Divider, LineBlock, PreparedSummaryFit
from toad.markdown_links import LinkContext
from toad.patch import DiffSettings
from toad.qt.lines import QtLineRenderer
from toad.qt.surface_document import QtSurfaceDocument
from toad.render_backend import RenderTask
from ui_theme.scheme import ColourScheme

_WORKER_RENDERER: tuple[tuple[ColourScheme, LinkContext, DiffSettings], QtLineRenderer] | None = None


def _cached_worker_renderer(
    scheme: ColourScheme, links: LinkContext, diff: DiffSettings,
) -> QtLineRenderer:
    """Reuse one `QtLineRenderer` per persistent render worker process across batches when
    `(scheme, links, diff)` is unchanged instead of rebuilding `MarkdownIt` on every row."""
    global _WORKER_RENDERER
    key = (scheme, links, diff)
    cached = _WORKER_RENDERER
    if cached is not None and cached[0] == key:
        return cached[1]
    renderer = QtLineRenderer(scheme, links, diff)
    _WORKER_RENDERER = (key, renderer)
    return renderer


@dataclass(frozen=True)
class QtRowPreparation(BlockPreparation):
    """One Qt row's immutable presentation declarations, safe across either transport."""

    scheme: ColourScheme
    links: LinkContext
    diff: DiffSettings
    width: int
    summary_fit: PreparedSummaryFit = field(kw_only=True)
    headed: int
    """How many of the row's first blocks are also rendered each on its own (`RenderedRow.leading`)."""
    pinned: tuple[Divider, ...]
    """The header the row pins, rendered on its own (`RenderedRow.pinned`): it need not be one of
    the row's blocks (a later part of a message pins a header only its first part draws)."""
    trailing: int = 0
    """How many trailing status blocks sit at the end of `self.blocks`; splitting them lets a
    notification answer update the 1-line footer inline without re-rendering Markdown body HTML."""

    def render(self, renderer: QtLineRenderer | None = None) -> RenderedRow:
        base = renderer if renderer is not None else _cached_worker_renderer(self.scheme, self.links, self.diff)
        bound = base.at_width(self.width, summary_fit=self.summary_fit)
        per_block = tuple(bound.project_value(block) for block in self.blocks)
        providers = tuple(provider for _index, group in self.surface_slots for provider in group)
        return RenderedRow.from_blocks(
            self.blocks,
            per_block,
            bound.project_value,
            headed=self.headed,
            pinned=self.pinned,
            trailing=self.trailing,
        ).with_surfaces(providers)


@dataclass(frozen=True)
class RenderedRow(HtmlRow):
    """A history row as a render process hands it back: everything the window reads of the
    row's rendering. The UI process renders nothing."""

    leading: tuple[str, ...]
    """Each leading block's rich text alone, in order: what the pin measures to place the
    window's top row among the row's header blocks."""
    pinned: tuple[tuple[Divider, str], ...]
    """Each header the row pins, and its rich text."""
    prefix_html: str = ""
    """Everything in `html` before the trailing status blocks, reused across status updates."""
    blocks_html: tuple[str, ...] = ()
    """Per-block HTML in block order so width changes recompose only width-sensitive blocks."""

    @classmethod
    def from_blocks(
        cls,
        blocks: tuple[LineBlock, ...],
        per_block: tuple[str, ...],
        render_header: Callable[[Divider], str],
        *,
        headed: int,
        pinned: tuple[Divider, ...],
        trailing: int,
    ) -> RenderedRow:
        full_html = "".join(per_block)
        prefix_html = (
            "".join(per_block[:len(per_block) - trailing])
            if 0 < trailing <= len(per_block)
            else full_html
        )
        pinned_out: list[tuple[Divider, str]] = []
        for header in pinned:
            rendered_header: str | None = None
            for i, block in enumerate(blocks):
                if block == header:
                    rendered_header = per_block[i]
                    break
            if rendered_header is None:
                rendered_header = render_header(header)
            pinned_out.append((header, rendered_header))
        return cls(full_html, per_block[:headed], tuple(pinned_out), prefix_html, per_block)

    def recompose_for_width(
        self,
        blocks: tuple[LineBlock, ...],
        renderer: QtLineRenderer,
        *,
        headed: int,
        pinned: tuple[Divider, ...],
        trailing: int,
    ) -> RenderedRow | None:
        """Rebuild this row at a new layout width by reusing width-independent block HTML
        and re-rendering only width-sensitive inline blocks (`Divider`, `Summary`). Returns
        ``None`` if any block requires worker-side width rendering (e.g. `Patch`)."""
        if len(self.blocks_html) != len(blocks):
            return None
        recomposed: list[str] = []
        for block, existing in zip(blocks, self.blocks_html):
            updated = block.recompose_for_width(existing, renderer)
            if updated is None:
                return None
            recomposed.append(updated)
        assembled = RenderedRow.from_blocks(
            blocks,
            tuple(recomposed),
            lambda header: header.inline_html(renderer),
            headed=headed,
            pinned=pinned,
            trailing=trailing,
        )
        return self._with_rendered(assembled)

    def _with_rendered(self, assembled: RenderedRow) -> RenderedRow:
        return assembled

    def with_status_tail(self, trailing_parts: tuple[str, ...]) -> RenderedRow:
        """Replace the trailing status block HTML in place while preserving surfaces."""
        trailing_html = "".join(trailing_parts)
        blocks_html = (
            (*self.blocks_html[:-len(trailing_parts)], *trailing_parts)
            if len(self.blocks_html) >= len(trailing_parts)
            else self.blocks_html
        )
        return self._with_rendered(
            RenderedRow(
                self.prefix_html + trailing_html,
                self.leading,
                self.pinned,
                self.prefix_html,
                blocks_html,
            )
        )

    def with_surfaces(self, providers: tuple[CommsSurfaceProvider, ...]) -> RenderedRow:
        if not providers:
            return self
        return RenderedSurfaceRow(
            self.html, self.leading, self.pinned, self.prefix_html, self.blocks_html, providers=providers,
        )


@dataclass(frozen=True, kw_only=True)
class RenderedSurfaceRow(RenderedRow):
    """Native attachments precede the footer that notification updates patch in place."""

    providers: tuple[CommsSurfaceProvider, ...]

    def _with_rendered(self, assembled: RenderedRow) -> RenderedRow:
        return assembled.with_surfaces(self.providers)

    def fill(self, document: QtSurfaceDocument) -> None:
        document.setHtml(self.prefix_html)
        for provider in self.providers:
            document.append_provider(provider)
        trailing_html = self.html[len(self.prefix_html):]
        if trailing_html:
            cursor = QTextCursor(document)
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertBlock()
            cursor.setCharFormat(QTextCharFormat())
            cursor.insertHtml(trailing_html)


@dataclass(frozen=True)
class QtHistoryRowBatchRenderTask(RenderTask[tuple[RenderedRow, ...]]):
    """Rows the shared pager asks be prepared ahead of drawing them, submitted through the
    launch's `app.render_processes` as Textual's `TranscriptLinesBatchRenderTask` is.

    The task carries each row's presentation declarations and nothing else; its result is
    one formatting per row, in order. Which cache key a formatting lands under is the
    delegate's own fact and never crosses the process boundary: a key that went to a worker
    and came back was a copy that no longer matched the one the delegate asks under, so
    every prepared row was dropped, rendered again inside the UI process, measured as an
    estimate and laid out again when that second render landed (a 229-row scroll-back:
    490 rows rendered twice, about 130 whole layouts).
    """

    rows: tuple[QtRowPreparation, ...]

    def execute(self) -> tuple[RenderedRow, ...]:
        renderer: QtLineRenderer | None = None
        last_key: tuple[ColourScheme, LinkContext, DiffSettings] | None = None
        results: list[RenderedRow] = []
        for preparation in self.rows:
            key = (preparation.scheme, preparation.links, preparation.diff)
            if renderer is None or key != last_key:
                renderer = _cached_worker_renderer(preparation.scheme, preparation.links, preparation.diff)
                last_key = key
            results.append(preparation.render(renderer))
        return tuple(results)

    def result_size(self, result: tuple[RowFormatting, ...]) -> int:
        return 64 * (len(result) + 1)


@dataclass(frozen=True)
class PreparedOnFill(RowFormatting):
    """A row's formatting prepared only when a measurement needs it: one that answers from its
    cache never resolves it, so it never pays for the preparation. What it resolves to may be
    the row's pending stand-in, which the measurement estimates instead of laying out."""

    prepare: Callable[[], RowFormatting]

    def resolved(self) -> RowFormatting:
        return self.prepare().resolved()

    def fill(self, document: QTextDocument) -> None:
        self.prepare().fill(document)
