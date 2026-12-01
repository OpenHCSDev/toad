"""A view's settings pages in the Qt client: each setting names where its value comes from, an
unset one previews the global value, a typed value overrides it for this view and Reset gives
it back, and a setting no view may override writes the global settings."""

import asyncio
import sys

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QLineEdit, QStyle, QStyleOptionButton
from pyqt_reactive.forms.parameter_form_manager import ParameterFormManager

from toad.preferences import SETTINGS
from tools.qt_drive import Scenario, main, until

WIDTH = "ui.column_width"


class ViewSettingsScenario(Scenario):
    summary = "a view's settings page names each value's source, overrides, resets, and writes global-only settings globally"

    def drawn(self, path: str):
        """The editor, label and Reset button the shown page draws for ``path``, once built."""
        form = self.shown_form()
        for manager in (form, *form.findChildren(ParameterFormManager)):
            for name, widget in manager.widgets.items():
                if manager._object_state_path_for_field(name).value == path:
                    return widget, manager.labels[name], manager.reset_buttons[name]
        return None

    def shown_form(self) -> ParameterFormManager:
        """The form of the settings page the pane's picker shows."""
        menu = self.app.thread_pane.menu
        return menu.entries[menu.picker.currentIndex()].widget.form

    async def show_page(self, group: str) -> None:
        """Pick the settings page of one top-level group, as a person picks it."""
        menu = self.app.thread_pane.menu
        state = self.page.configuration_state
        index = next(i for i, entry in enumerate(menu.entries) if entry.identity == state.field(group).path)
        menu.picker.setCurrentIndex(index)
        await until(self.page_drawn, f"the {group} page's form")

    def page_drawn(self) -> bool:
        form = self.shown_form()
        return any(manager.widgets for manager in (form, *form.findChildren(ParameterFormManager)))

    async def run(self) -> None:
        app = self.app
        app.resize(1200, 900)
        await self.open_named("#team")
        state = self.page.configuration_state
        globals_ = app.saved_settings.state
        app.thread_side.toggle_pane()
        await asyncio.sleep(1.0)

        # An unset setting previews the global value and says it inherits it.
        await self.show_page("ui")
        await until(lambda: self.drawn(WIDTH) is not None, WIDTH)
        width, label, reset = self.drawn(WIDTH)
        assert isinstance(width, QLineEdit), type(width)
        app.saved_settings.set(SETTINGS.ui.column_width, 83)
        await until(lambda: width.placeholderText() == "83", f"the inherited width preview, not {width.placeholderText()!r}")
        assert width.text() == "", width.text()
        assert label.source == "Inherited from global defaults", f"the source line reads {label.source!r}"

        # A typed value is this view's own; the global one stays.
        width.setFocus()
        QTest.keyClicks(width, "91")
        QTest.keyClick(width, Qt.Key.Key_Return)
        await until(lambda: state.parameters[WIDTH] == 91, "the typed width")
        await until(lambda: label.source == "Override for this object", f"the override's source line, not {label.source!r}")
        assert globals_.parameters[WIDTH] == 83, globals_.parameters[WIDTH]

        # Reset gives the setting back to the global value.
        QTest.mouseClick(reset, Qt.MouseButton.LeftButton)
        await until(lambda: state.parameters[WIDTH] is None, "the reset width")
        await until(lambda: label.source == "Inherited from global defaults", f"the reset source line, not {label.source!r}")
        await until(lambda: width.placeholderText() == "83", f"the preview after reset, not {width.placeholderText()!r}")

        # A setting no view may override is the global one: toggling it here writes it there.
        toggle = None
        paged = {entry.identity for entry in self.app.thread_pane.menu.entries}
        for path in sorted(state.global_paths):
            if state.field(path.split(".")[0]).path not in paged:
                continue
            await self.show_page(path.split(".")[0])
            await asyncio.sleep(0.3)
            drawn = self.drawn(path)
            if drawn is not None and isinstance(drawn[0], QCheckBox):
                toggle = (path, *drawn)
                break
        assert toggle is not None, f"no global-only setting drawn as a checkbox among {sorted(state.global_paths)}"
        path, box, label, _reset = toggle
        assert label.source == "Global setting · applies to every view", f"the source line reads {label.source!r}"
        before = state.get_resolved_value(path)
        # A person taps the box itself: the form stretches the checkbox across its row, and
        # Qt's checkbox takes a press only on its indicator and text.
        option = QStyleOptionButton()
        box.initStyleOption(option)
        indicator = box.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, box)
        QTest.mouseClick(box, Qt.MouseButton.LeftButton, pos=indicator.center())
        await asyncio.sleep(0.5)
        written = globals_.parameters[path] == (not before)
        assert written, (f"{path}: clicked a box showing {before}; it now shows {box.isChecked()}, "
                         f"the global setting holds {globals_.parameters[path]!r}, this view's {state.parameters[path]!r}")
        assert state.parameters[path] is None, f"{path} became this view's own: {state.parameters[path]!r}"
        assert label.source == "Global setting · applies to every view", f"the source line reads {label.source!r}"
        self.report("done", global_setting=path, width_global=globals_.parameters[WIDTH])


if __name__ == "__main__":
    main(sys.argv)
