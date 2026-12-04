"""A view's Settings page in the Qt client: the picker lists one Settings entry, the page shows
each settings group as a section, every value names the scope it comes from, an unset one
previews what it inherits, a typed value overrides it for the view's scope and Reset gives it
back, and a setting no scope may hold writes the global settings."""

import asyncio
import sys

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QCheckBox, QLineEdit, QStyle, QStyleOptionButton
from pyqt_reactive.forms.parameter_form_manager import ParameterFormManager

from toad.preferences import SETTINGS
from toad.qt.placement import QtSettingsProperties
from toad.qt.sidebar_panel import QtSidebarPanelFrame
from tools.qt_drive import Scenario, main, until

WIDTH = "ui.column_width"


class ViewSettingsScenario(Scenario):
    summary = "one Settings page: sections, each value's scope, override, reset, global-only writes"

    def settings_page(self) -> QtSettingsProperties:
        return self.app.thread_pane.menu.entries[self.app.thread_pane.menu.picker.currentIndex()].widget

    def drawn(self, path: str):
        """The editor, label and Reset button the page draws for ``path``, once built."""
        for form in self.settings_page()._forms:
            for manager in (form, *form.findChildren(ParameterFormManager)):
                for name, widget in manager.widgets.items():
                    if manager._object_state_path_for_field(name).value == path:
                        return widget, manager.labels[name], manager.reset_buttons[name]
        return None

    def section(self, title: str) -> QtSidebarPanelFrame:
        return next(section for section in self.settings_page().findChildren(QtSidebarPanelFrame)
                    if section.panel_title == title)

    async def run(self) -> None:
        app = self.app
        app.resize(1200, 900)
        await self.open_named("#team")
        state = self.page.configuration_state
        globals_ = app.saved_settings.state
        app.thread_side.toggle_pane()
        await asyncio.sleep(1.0)

        menu = app.thread_pane.menu
        titles = [entry.spec.title for entry in menu.entries]
        assert titles.count("Settings") == 1, titles
        assert "Agent settings" not in titles, titles
        assert not any(title.endswith(" settings") for title in titles), titles
        menu.picker.setCurrentIndex(titles.index("Settings"))
        await until(lambda: isinstance(self.settings_page(), QtSettingsProperties), "the Settings page")
        page = self.settings_page()
        sections = [section.panel_title for section in page.findChildren(QtSidebarPanelFrame)]
        assert sections == ["Interface", "Sidebar", "Agent", "Tool calls"], sections
        assert "Notifications" not in sections and "Layout" not in sections, sections
        scope = state.scope
        assert page.scope_combo.currentText() == scope.label, page.scope_combo.currentText()
        project = scope.ancestry()[1]
        # A person opens a section by its chevron; each opens closed.
        assert self.section("Interface").is_collapsed()
        self.section("Interface")._chevron.click()
        assert not self.section("Interface").is_collapsed()
        await until(lambda: self.drawn(WIDTH) is not None, WIDTH)
        width, label, reset = self.drawn(WIDTH)
        assert isinstance(width, QLineEdit), type(width)

        # An unset setting previews the global value visually, hides Reset, and keeps provenance on tooltip.
        app.saved_settings.set(SETTINGS.ui.column_width, 83)
        await until(lambda: width.placeholderText() == "83", f"the inherited width preview, not {width.placeholderText()!r}")
        assert width.text() == "", width.text()
        assert label.source is None, f"expected no inline source spam, got {label.source!r}"
        assert label.toolTip() == "Inherited from Global", f"tooltip reads {label.toolTip()!r}"
        assert not reset.isVisible(), "Reset button should be hidden when inherited"

        # The project's value reaches the channel, previewed visually and named in tooltip.
        project_state = app.saved_settings.scope_settings(project.ancestry())
        project_state.field(WIDTH).edit(77)
        await until(lambda: width.placeholderText() == "77", f"the project width, not {width.placeholderText()!r}")
        await until(lambda: label.toolTip() == f"Inherited from {project.label}", f"the project tooltip, not {label.toolTip()!r}")
        assert not reset.isVisible()

        # A typed value is this scope's own; the compact inline [↺] reset button appears.
        width.setFocus()
        QTest.keyClicks(width, "91")
        QTest.keyClick(width, Qt.Key.Key_Return)
        await until(lambda: state.parameters[WIDTH] == 91, "the typed width")
        await until(lambda: label.toolTip() == f"Override for {scope.label}", f"the override tooltip, not {label.toolTip()!r}")
        await until(lambda: reset.isVisible(), "Reset button appears on override")
        assert reset.text().endswith("↺"), reset.text()
        assert project_state.parameters[WIDTH] == 77 and globals_.parameters[WIDTH] == 83

        # Reset gives the setting back to the inherited value and hides itself again.
        QTest.mouseClick(reset, Qt.MouseButton.LeftButton)
        await until(lambda: state.parameters[WIDTH] is None, "the reset width")
        await until(lambda: not reset.isVisible(), "Reset button hides after reset")
        await until(lambda: label.toolTip() == f"Inherited from {project.label}", f"the reset tooltip, not {label.toolTip()!r}")
        await until(lambda: width.placeholderText() == "77", f"the preview after reset, not {width.placeholderText()!r}")
        project_state.field(WIDTH).reset()

        # Global-only sections appear at Global scope and write directly to global settings.
        page.scope_combo.setCurrentIndex(0)
        page._scope_activated(0)
        await until(lambda: any(s.panel_title == "Notifications" for s in page.findChildren(QtSidebarPanelFrame)), "Global Notifications section")
        self.section("Notifications")._chevron.click()
        path = "notifications.enable_sounds"
        await until(lambda: self.drawn(path) is not None, path)
        box, label, _reset = self.drawn(path)
        assert isinstance(box, QCheckBox), type(box)
        assert label.source is None, f"expected no inline source spam, got {label.source!r}"
        assert label.toolTip() == "Global setting", f"tooltip reads {label.toolTip()!r}"
        before = globals_.get_resolved_value(path)
        # A person taps the box itself: the form stretches the checkbox across its row, and
        # Qt's checkbox takes a press only on its indicator and text.
        option = QStyleOptionButton()
        box.initStyleOption(option)
        indicator = box.style().subElementRect(QStyle.SubElement.SE_CheckBoxIndicator, option, box)
        QTest.mouseClick(box, Qt.MouseButton.LeftButton, pos=indicator.center())
        await asyncio.sleep(0.5)
        assert globals_.parameters[path] == (not before), (
            f"{path}: clicked a box showing {before}; the global setting holds {globals_.parameters[path]!r}")
        assert state.parameters[path] is None, f"{path} became this scope's own: {state.parameters[path]!r}"
        self.report("done", sections=sections, scope=scope.label)


if __name__ == "__main__":
    main(sys.argv)
