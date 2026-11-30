"""Qt-facing: a tap whose line left under the finger lands on what is there now (a notice retired between
press and release made the tap raise, 2026-11-30, Android)."""

import shiboken6
from PySide6.QtCore import QPointF
from PySide6.QtWidgets import QApplication, QWidget

from toad.qt.finger_press import Press


def test_a_press_on_a_destroyed_line_is_on_the_widget_now_under_it():
    application = QApplication.instance() or QApplication([])
    window = QWidget()
    window.resize(200, 200)
    line = QWidget(window)
    line.resize(200, 40)
    window.show()
    application.processEvents()
    press = Press(line, QPointF(window.mapToGlobal(window.rect().center())), True)
    assert press.within(line) and press.within(window)

    line.setParent(None)
    shiboken6.delete(line)

    assert press.target is window
    assert press.within(window)
    window.close()
