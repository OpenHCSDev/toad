"""Qt history derives horizontal extent and diff layout from the shared declarations."""

import asyncio
import os
import pickle
from pathlib import Path
from types import SimpleNamespace

from agent_comms.messaging.display_references import ProjectReferences
from pyqt_reactive.widgets.virtual_rows import HtmlRow
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication
import pytest

from toad.client.fragment_parts import Shown
from toad.markdown_links import LinkContext
from toad.client.connection import CoreConnection
from toad.client.line_blocks import CELL_SUMMARY_FIT, Divider, MutedRole, Span, Summary, ToolArgumentRole, ToolVerbRole
from toad.patch import (
    DiffSettings,
    NoWrapMode,
    SplitDiff,
    UnifiedDiff,
    WrapModeEnabled,
    parse_patch,
)
from toad.qt.history_delegate import HistoryRowDelegate
from toad.qt.lines import QtLineRenderer
from toad.qt.row_render import (
    QtHistoryRowBatchRenderTask,
    QtRowPreparation,
)
from toad.qt.row_tiles import RowPictures
from toad.qt.theme import current_scheme
from toad.qt.virtual_scroll import VirtualRowCanvas
from toad.render_processes import RenderProcessPool


def renderer(settings: DiffSettings) -> QtLineRenderer:
    return QtLineRenderer(
        current_scheme(os.environ),
        LinkContext(Path.cwd(), ProjectReferences()),
        settings,
    ).at_width(80)


def test_qt_diff_uses_the_shared_view_and_wrap_families(monkeypatch) -> None:
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    patch = parse_patch(
        "--- a/example.py\n+++ b/example.py\n@@ -1 +1 @@\n-"
        + "a" * 100
        + "\n+"
        + "b" * 100
        + "\n"
    )

    unified = renderer(DiffSettings(view=UnifiedDiff, wrap=NoWrapMode)).html((patch,))
    split = renderer(DiffSettings(view=SplitDiff, wrap=WrapModeEnabled)).html((patch,))

    assert unified.count("<tr>") == 2
    assert "white-space:pre-wrap" not in unified
    assert split.count("<tr>") == 1
    assert "white-space:pre-wrap" in split
    app.quit()


def test_qt_row_batch_is_data_only_at_the_process_boundary() -> None:
    patch = parse_patch("--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n-old\n+new\n")
    preparation = QtRowPreparation(
        (patch,),
        current_scheme(os.environ),
        LinkContext(Path.cwd(), ProjectReferences()),
        DiffSettings(),
        80,
        1,
        (Divider.titled("claude-a", MutedRole),),
        summary_fit=CELL_SUMMARY_FIT.prepared((patch,), 80),
    )
    task = QtHistoryRowBatchRenderTask((preparation,))

    restored = pickle.loads(pickle.dumps(task, protocol=5))

    row, = pickle.loads(pickle.dumps(restored.execute(), protocol=5))
    assert row.html.startswith("<p")
    # The row comes back with everything the window reads of it: its first block alone, for
    # the pin's measurement, and the header it pins, under the header the window asks by.
    (leading,), ((header, pinned),) = row.leading, row.pinned
    assert leading.startswith("<p") and "claude-a" in pinned
    assert header == preparation.pinned[0] and hash(header) == hash(preparation.pinned[0])


def test_qt_history_width_comes_from_the_rendered_document(monkeypatch) -> None:
    """A row's extent is what its document came out as when it was laid out: wrapped prose
    stays at the layout width, and so does a `pre` block (source, a tool's output), which
    folds there as the terminal's does; text declared not to wrap reports its own. The
    delegate keeps it with the height, so the size hint that reads it lays nothing out."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    delegate = HistoryRowDelegate(renderer(DiffSettings()), RowPictures(2 ** 20),
                                  RenderProcessPool(CoreConnection.helper_start))
    view = VirtualRowCanvas(delegate)
    font = QFont()
    try:
        delegate.measured_height("wrapped", font, 200, HtmlRow('<p style="white-space:pre-wrap">' + "x" * 200 + "</p>"))
        delegate.measured_height("intrinsic", font, 200, HtmlRow('<p style="white-space:pre">' + "x" * 200 + "</p>"))
        for name, source in (("source", "x" * 200), ("words", "word " * 60), ("coded", "<code>" + "x " * 150 + "</code>")):
            delegate.measured_height(name, font, 200, HtmlRow(f"<pre>{source}</pre>"))
            delegate.measured_height(name + " coloured", font, 200, HtmlRow(f'<pre style="color:#888888">{source}</pre>'))

        assert delegate.row_extent("wrapped", 200) == 200
        assert delegate.row_extent("intrinsic", 200) > 200
        for name in ("source", "words", "coded"):
            assert delegate.row_extent(name, 200) == 200, name
            assert delegate.row_extent(name + " coloured", 200) == 200, name
        assert delegate.row_extent("not laid out", 200) == 200
    finally:
        delegate.cleanup()
        view.deleteLater()
        app.quit()


def test_a_row_is_hinted_wider_than_the_window_only_while_code_does_not_wrap(monkeypatch) -> None:
    """A header's table lays out a pixel wider than the width it is given at half of all
    widths (Qt rounds its two rules up). While code wraps, as it does unless the reader says
    otherwise, no row is hinted wider than the layout, so the history has no sideways range
    for a finger to drag; with wrapping off, a row is hinted as wide as it came out."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    assert DiffSettings().wrap is WrapModeEnabled
    header = renderer(DiffSettings()).html((Divider.titled("Agent · 2026-11-22 01:11:32", MutedRole),))
    font = QFont()
    hinted = {}
    for settings in (DiffSettings(), DiffSettings(wrap=NoWrapMode)):
        delegate = HistoryRowDelegate(renderer(settings), RowPictures(2 ** 20),
                                      RenderProcessPool(CoreConnection.helper_start))
        view = VirtualRowCanvas(delegate)
        try:
            over = [width for width in range(300, 340)
                    if delegate.measured_height(("header", width), font, width, HtmlRow(header)) and
                    delegate.row_extent(("header", width), width) > width]
            assert over, "this test needs a header Qt lays out wider than its width"
            width = over[0]
            delegate.measured_height(("header", width), font, width, HtmlRow(header))
            hinted[settings.wrap] = delegate.hinted_width(("header", width), width) - width
        finally:
            delegate.cleanup()
            view.deleteLater()
    app.quit()

    assert hinted == {WrapModeEnabled: 0, NoWrapMode: 1}


def test_qt_tool_summary_is_clipped_by_the_shared_summary_owner() -> None:
    line_renderer = renderer(DiffSettings()).at_width(20)
    summary = Summary(
        (Span("Run", ToolVerbRole), Span(" " + "argument" * 20, ToolArgumentRole)),
        kept=(Span(" · done"),),
    )

    html = line_renderer.html((summary,))

    assert "argumentargument" not in html
    assert "…" in html
    assert " · done" in html


def test_intrinsic_tool_output_gives_the_shared_history_a_horizontal_range(monkeypatch) -> None:
    """A history row is rendered by the app's render processes and by nothing in this process:
    the row a view asks for goes to a worker, lands, and is laid out at its own extent."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    patch = parse_patch(
        "--- a/example.py\n+++ b/example.py\n@@ -1 +1 @@\n-"
        + "a" * 100
        + "\n+"
        + "b" * 100
        + "\n"
    )
    line_renderer = renderer(DiffSettings(view=UnifiedDiff, wrap=NoWrapMode))
    fragment = SimpleNamespace(
        key="patch",
        shown=Shown(),
        revision=1,
        has_blocks=True,
        line_blocks=(patch,),
        row_text="plain fallback",
        header_blocks=0,
        pinned_dividers=(),
    )

    async def shown() -> None:
        pool = RenderProcessPool(CoreConnection.helper_start, max_workers=1)
        pool.start()
        delegate = HistoryRowDelegate(line_renderer, RowPictures(2 ** 20), pool)
        view = VirtualRowCanvas(delegate)
        try:
            # The worker is another process (spawned here), so this reaches only this one.
            monkeypatch.setattr(QtLineRenderer, "html", lambda *args, **kwargs: pytest.fail(
                "a history row was rendered in the UI process"))
            view.model_rows.show((fragment,))
            view.resize(200, 200)
            view.show()
            async with asyncio.timeout(60):
                while not view.horizontalScrollBar().maximum():
                    app.processEvents()  # the paint that asks, the one-frame layout timer
                    view.execute_layout()
                    await asyncio.sleep(0.01)  # the worker's answer
        finally:
            delegate.cleanup()
            view.deleteLater()
            await pool.aclose()

    asyncio.run(shown())
    app.quit()


def test_qt_summary_expands_to_fill_wider_viewport_and_thinking_is_not_capped_at_56(monkeypatch) -> None:
    """Inline Summary rows (tool calls and collapsed thinking) fit exact Qt font pixel widths
    and expand as the viewport widens without leaving a wide dead gap on the right."""
    from toad.client.agent_activity import collapsible_thinking_blocks
    from pyqt_reactive.android.glyph_fonts import install_glyph_fonts

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    install_glyph_fonts(app)
    font = QFont(app.font())
    font.setPointSizeF(font.pointSizeF() * 1.35)
    delegate = HistoryRowDelegate(renderer(DiffSettings()), RowPictures(2 ** 20),
                                  RenderProcessPool(CoreConnection.helper_start))
    view = VirtualRowCanvas(delegate)
    view.setFont(font)
    long_arg = " " + "/workspace/project/processing/backends/" * 4
    tool_summary = Summary(
        (Span("· 🔧 ", MutedRole), Span("Run", ToolVerbRole), Span(long_arg, ToolArgumentRole)),
        kept=(Span(" · running", MutedRole),),
    )
    thinking_blocks = collapsible_thinking_blocks(
        "Investigating why long thinking previews stopped expanding once the window widened " * 4,
        details_open=False,
    )
    tool_frag = SimpleNamespace(
        key="tool-wide", shown=Shown(), revision=1, has_blocks=True,
        line_blocks=(tool_summary,), row_text="plain", header_blocks=0, pinned_dividers=(),
    )
    think_frag = SimpleNamespace(
        key="think-wide", shown=Shown(), revision=1, has_blocks=True,
        line_blocks=thinking_blocks, row_text="plain", header_blocks=0, pinned_dividers=(),
    )
    try:
        doc_narrow = delegate.final_document_for(tool_frag, font, 500)
        doc_wide = delegate.final_document_for(tool_frag, font, 1200)
        assert doc_narrow is not None and doc_wide is not None
        assert len(doc_wide.toPlainText()) > len(doc_narrow.toPlainText()) + 50
        assert doc_wide.idealWidth() <= 1200
        assert 1200 - doc_wide.idealWidth() < 32

        think_wide = delegate.final_document_for(think_frag, font, 1200)
        assert think_wide is not None
        assert len(think_wide.toPlainText()) > 90
    finally:
        delegate.cleanup()
        view.deleteLater()
        app.quit()


def test_virtual_canvas_skips_scroll_blit_when_geometry_or_arrivals_are_dirty(monkeypatch) -> None:
    """scrollContentsBy only bit-blits viewport pixels after a clean full-viewport paint of
    the current geometry revision with no active arrival slides."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance() or QApplication([])
    delegate = HistoryRowDelegate(renderer(DiffSettings()), RowPictures(2 ** 20),
                                  RenderProcessPool(CoreConnection.helper_start))
    view = VirtualRowCanvas(delegate)
    scrolled: list[tuple[int, int]] = []
    monkeypatch.setattr(view.viewport(), "scroll", lambda dx, dy, *_a: scrolled.append((dx, dy)))
    try:
        # Before any clean full paint, scrollContentsBy must repaint instead of blitting.
        view.scrollContentsBy(0, -24)
        assert scrolled == []

        # After a clean settled full paint matching _geometry_revision, blitting is allowed.
        view._painted_geometry_revision = view._geometry_revision
        view.scrollContentsBy(0, -24)
        assert scrolled == [(0, -24)]

        # Active arrivals disable bit-blitting so shifted/fading rows never smear.
        scrolled.clear()
        view.has_active_arrivals = True
        view.scrollContentsBy(0, -12)
        assert scrolled == []

        # Splicing rows advances _geometry_revision, disabling blitting until the next clean paint.
        view.has_active_arrivals = False
        view._rows_spliced(0, 0, 1, 0)
        view.scrollContentsBy(0, -12)
        assert scrolled == []
    finally:
        delegate.cleanup()
        view.deleteLater()
        app.quit()


def test_tool_transcript_fragment_revision_distinguishes_start_from_end() -> None:
    """Split tool_start and tool_end fragments sharing a tool_call_id must not share a
    row-cache revision."""
    from agent_comms.nominal.field_codec import ToolCallId
    from agent_comms.transcript.transcript_events import ToolEndTranscript, ToolStartTranscript
    from toad.acp.status import ToolCallStatus
    from toad.client.transcript_fragments import ToolTranscriptFragment

    cid = ToolCallId("call-1")
    start = ToolStartTranscript(position=1, timestamp=1.0, tool_call_id=cid, tool_name="bash", raw_input={"command": "echo hi"})
    end = ToolEndTranscript(position=2, timestamp=2.0, tool_call_id=cid, tool_name="bash", text="hi", ok=True)
    frag_start = ToolTranscriptFragment((start,), tool_call=ToolCallStatus.from_transcript((start,)), output_parts=())
    frag_end = ToolTranscriptFragment((end,), tool_call=ToolCallStatus.from_transcript((end,)), output_parts=())
    assert frag_start.revision != frag_end.revision

