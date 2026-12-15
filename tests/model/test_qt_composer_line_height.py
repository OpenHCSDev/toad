"""The input box holds its own text: the editor's height for n lines is the height Qt lays
those lines out at, so a one-line box never has a pixel of scroll range for a touch drag to
move its text half a line up (Tristan's screenshot, 2026-11-30: "Clipped" cut at the top)."""

from types import SimpleNamespace

import pytest
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from toad.qt.composer import ComposerEditor
from toad.key_modes import Standard

_CLIPPED_CLIPPED_ROSTER: tuple[str, ...] = ('Clipped', '日本語のテキスト', 'Clipped 👍', 'مرحبا بالعالم')


def editor_at(point_size: float) -> ComposerEditor:
    QApplication.instance() or QApplication([])
    editor = ComposerEditor(SimpleNamespace(
        settings=SimpleNamespace(ui=SimpleNamespace(key_mode=Standard)),
        focus_changed=lambda _focused: None,
    ))
    font = QFont(editor.font())
    font.setPointSizeF(point_size)
    editor.setFont(font)
    editor.document().setDefaultFont(font)
    return editor


@pytest.mark.parametrize("text", _CLIPPED_CLIPPED_ROSTER)
@pytest.mark.parametrize("point_size", (11.25, 13.275, 16.6875, 26.475))
def test_a_one_line_box_holds_its_line_at_a_fractional_font_size(monkeypatch, point_size, text):
    """A line in a taller fallback font (Japanese, emoji) is held at its own laid-out height."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    editor = editor_at(point_size)
    editor.setPlainText(text)
    editor.setFixedHeight(editor.height_for(1))
    editor.resize(400, editor.height_for(1))
    editor.show()
    QApplication.processEvents()

    assert editor.verticalScrollBar().maximum() == 0
    editor.verticalScrollBar().setValue(editor.verticalScrollBar().maximum())
    assert editor.contentOffset().y() == editor.document_margin()


@pytest.mark.parametrize("text", _CLIPPED_CLIPPED_ROSTER)
@pytest.mark.parametrize("point_size", (11.25, 13.275, 16.6875, 26.475))
def test_typing_a_first_line_never_shrinks_the_box(monkeypatch, point_size, text):
    """A line laid out shorter than the probe (Arabic) holds the empty box's height, so typing
    never bounces the box; a taller one only ever grows it."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    editor = editor_at(point_size)
    empty = editor.height_for(1)
    editor.setPlainText(text)
    assert editor.height_for(1) >= empty
    assert (editor.height_for(1) == empty) == (
        max(editor.laid_out_line_heights()) <= editor.line_height())
