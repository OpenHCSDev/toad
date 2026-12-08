"""Pure function tests for inline span parsing and receipt column wrapping."""

from __future__ import annotations
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock
from agent_comms.coordination.errors import CoordinationReadUnavailable
from agent_comms.transport.remote_core import ConnectorObserverClosed
from PySide6.QtCore import QRect
from PySide6.QtGui import QBrush, QColor, QTextDocument
from PySide6.QtWidgets import QApplication, QTreeWidget, QTreeWidgetItem, QWidget
from toad.client.fragments import Shown, WireMessage
from toad.client.history_state import LatestReplacementViewportRequest
from toad.client.wire_pages import ObservedViewportRequest, RestyledViewportRequest
from toad.key_modes import Standard, VimInsert
from toad.markdown_links import LinkContext
from toad.preferences import DiffSettings
from toad.qt.history import QtHistoryWindow
from toad.qt.history_delegate import HistoryRowDelegate
from toad.qt.history_overlays import QtJumpBar
from toad.qt.lines import QtLineRenderer
from toad.qt.name_wave import QtSessionTabBar, QtTabWave
from toad.qt.overlay_scrollbar import OverlayScrollBar
from toad.qt.prompt_stack import QtInfoBar
from toad.qt.row_tiles import RowPictures
from toad.qt.theme import current_scheme
from toad.qt.virtual_scroll import VirtualRowCanvas
from toad.qt.sidebar_tree import ConversationRows, SidebarItem, TreeItemRows
from ui_theme.clock import AnimationClock
from toad.session_observation import GoalObservation, SessionObservation
from toad.sidebar_placement import BottomSidebarEdge, HeightSidebarEdge


def test_inline_spans_isolates_unmatched_backticks_and_rejects_dotdot_ranges() -> None:
    """An unmatched backtick on one line must never invert subsequent lines into `code_inline`
    (which collapses newlines and eats spaces), and numeric ranges like `row[4..5]` must not
    match `_PATH_PATTERN` as clickable files."""
    from agent_comms.messaging.display_references import ProjectReferences
    from toad.client.line_blocks import CodeRole, TextRole
    from toad.inline_spans import inline_spans
    from toad.markdown_links import _PATH_PATTERN

    context = LinkContext(Path("."), ProjectReferences())
    body = (
        "1. Line with stray `backtick and `KNOBS` cleanly.\n"
        "### 2. Next heading should stay normal prose\n"
        "It spammed `grep` because `sft_v4` had only `3` examples in row[4..5] and row[2..3]."
    )
    spans = inline_spans(body, context)
    rendered = "".join(span.text for span in spans)
    assert "### 2. Next heading should stay normal prose" in rendered
    assert "It spammed grep because sft_v4 had only 3 examples" in rendered
    # Line 3's prose is TextRole, and its backticked tokens are CodeRole (not inverted).
    assert any(span.text == "grep" and span.role is CodeRole for span in spans)
    assert any(span.text == "sft_v4" and span.role is CodeRole for span in spans)
    assert any("It spammed " in span.text and span.role is TextRole for span in spans)

    # `4..5` and `2..3` must not match as bare filenames; real filenames still match.
    assert [m.group("path") for m in _PATH_PATTERN.finditer("row[4..5] and row[2..3]")] == []
    assert [m.group("path") for m in _PATH_PATTERN.finditer("see src/foo.py and archive.tar.gz")] == [
        "src/foo.py", "archive.tar.gz"
    ]


def test_span_columns_wraps_only_between_whole_receipt_cells(monkeypatch) -> None:
    """`QtLineRenderer.span_columns` keeps every `name: status` receipt cell unbroken and
    wraps flush-left only between cells (never splitting `pm-trainer: Read` from `20:18`)."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    _app = QApplication.instance() or QApplication([])
    import inspect
    from PySide6.QtGui import QTextDocument
    from toad.client.line_blocks import MutedRole, NameRole, OpenTarget, Span, SpanColumns
    from toad.markdown_links import ReferenceContext

    scheme = current_scheme(os.environ)
    concrete = [c for c in ReferenceContext.__subclasses__() if not inspect.isabstract(c)][0]
    renderer = QtLineRenderer(scheme, LinkContext(Path("."), concrete()), DiffSettings())

    pairs = (
        ("pm-eval-loop", ": Read 20:18"),
        ("pm-trainer", ": Read 20:18"),
        ("pm-trainer-f", ": Read 20:18"),
        ("agy-model", ": Sent"),
        ("pm-pbt", ": Sent"),
        ("pm-trainer-c", ": Sent"),
    )
    block = SpanColumns(tuple((Span(name, NameRole, OpenTarget(name)), Span(status, MutedRole))
                              for name, status in pairs), indent=2)
    doc = QTextDocument()
    doc.setDocumentMargin(0)
    doc.setTextWidth(260)
    doc.setHtml(renderer.html((block,)))
    _ = doc.size()

    lines: list[str] = []
    text_block = doc.begin()
    while text_block.isValid():
        layout = text_block.layout()
        for idx in range(layout.lineCount()):
            line = layout.lineAt(idx)
            lines.append(text_block.text()[line.textStart():line.textStart() + line.textLength()].strip())
        text_block = text_block.next()

    assert len(lines) >= 2, "must wrap across multiple lines at phone width"
    # Every `name: status` pair appears intact on a single visual line.
    for name, status in pairs:
        expected = (name + status).replace(" ", "\u00a0").replace("-", "\u2011")
        assert any(expected in line for line in lines), f"{expected!r} split across lines: {lines}"
        assert all(not line.startswith("\u00a0") for line in lines)
