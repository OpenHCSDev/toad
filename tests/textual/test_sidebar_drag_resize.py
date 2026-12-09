"""Textual-facing: captured resize, hover and keys; zero-motion release preserves intent on every edge."""

import pytest

from toad.key_modes import Standard
from toad.keymap import KeymapRow
from toad.settings_schema import SETTINGS
from toad.widgets.sidebar_chrome import SidebarAction

from formbridge.key_declarations import RightKey
from toad.sidebar_placement import HeightSidebarEdge, SidebarEdge, WidthSidebarEdge
from toad.widgets.side_bar import (
    SideBarToggle,
    SidebarResizeHandle,
    SidebarSlider,
    TabHistoryControls,
)


@pytest.mark.parametrize("side", SidebarEdge.members_with(WidthSidebarEdge))
async def test_resize_by_edge_drag_slider_and_keys_follows_the_side(workspace, side):
    async with workspace.app(size=(120, 40)) as ui:
        app, pilot = ui.textual
        bar = app.workspace_chrome.channels
        app.sidebar_layout.move(bar.placement_identity, side)
        app.sidebar_layout.resize(bar.placement_identity, 30)
        app.workspace_chrome.refresh_layout()
        await ui.step()
        slider = bar.extent_slider
        handle = bar.query_one(SidebarResizeHandle)
        toggle = bar.query_one(SideBarToggle)
        assert (toggle.region.right == handle.region.x if side.sign > 0
                else toggle.region.x == handle.region.right), (side, toggle.region, handle.region)
        direction = side.sign
        assert slider.reversed == (side.sign < 0)
        for theme in ("ansi-dark", "textual-dark"):
            app.theme = theme
            ui.conversation.prompt.focus()
            await pilot.hover(app.screen.query_one(TabHistoryControls))
            await ui.step()
            normal = handle._paint_state.foreground
            assert await pilot.hover(handle, offset=(0, 3))
            await ui.step()
            assert handle._paint_state.foreground != normal and "hover" in handle.pseudo_classes
            for selector in (f"#sidebar-{side.opposite().declared_name}", "#sidebar-float"):
                button = bar.query_one(selector, SidebarAction)
                normal = button._paint_state.background
                assert await pilot.hover(button)
                await ui.step()
                assert button._paint_state.background != normal
                await pilot.hover(handle, offset=(0, 3))
        start = handle.region.x
        y = handle.region.y + 3
        old_width = bar.size.width
        assert await pilot.mouse_down(handle, offset=(0, 3))
        assert not app.screen._selecting, "Resize handle started a text selection"
        await pilot.hover(offset=(start + direction * 12, y))
        assert not app.screen._selecting, "Resize drag traversed selectable content"
        await pilot.mouse_up(offset=(start + direction * 12, y))
        await ui.step()
        assert bar.size.width == old_width + 12, (side, bar.size, old_width)
        assert slider.value == bar.placement.extent_percent == 40
        assert not handle._gesture.holds_pointer and app.mouse_captured is None

        # The physical arrow keys and slider endpoints mirror as well.
        slider.focus()
        await ui.press("right" if side.sign > 0 else "left")
        assert slider.value == 41
        await ui.press("left" if side.sign > 0 else "right")
        assert slider.value == 40
        remapped_key = "ctrl+f6"  # Plain f6 already belongs to TextArea's Select line.
        remap = app.settings.ui.keymap.changed(KeymapRow.of(RightKey(), Standard), (remapped_key,))
        app.saved_settings.set(SETTINGS.ui.keymap.bindings, remap.bindings)
        for control in (slider, handle):
            control.focus()
            await ui.press("right")
            assert slider.value == 40
            await ui.press(remapped_key)
            assert slider.value == 40 + direction
            await ui.press("left")
            assert slider.value == 40
        inward = slider.size.width - 1 if side.sign > 0 else 0
        assert await pilot.mouse_down(slider, offset=(inward, 0))
        assert not app.screen._selecting, "Width slider started a text selection"
        assert await pilot.mouse_up(slider, offset=(inward, 0))
        await ui.step()
        assert slider.value == 50 and bar.size.width == 60, (side, slider.value, bar.region)
        outward = 4 if side.sign > 0 else slider.size.width - 1
        # Width changes on press, then the capture owner gets the release.
        # A final Click may land outside the track it has just resized.
        # The track's wall end is 0: let go there and the pane folds, keeping the extent it
        # had before the press, so revealing it reopens at that width.
        assert await pilot.mouse_down(slider, offset=(outward, 0))
        await pilot.mouse_up(offset=(slider._drag_origin_x + outward, slider.region.y))
        await ui.step()
        assert bar.collapsed and bar.placement.extent_percent == 50, (side, bar.placement, slider.value, slider.minimum)
        assert not handle.display
        assert toggle.region == bar.region
        bar.reveal()
        await ui.step()
        assert handle.display and bar.size.width == 60, (side, bar.region)


@pytest.mark.parametrize("side", SidebarEdge.members_with(SidebarEdge))
async def test_zero_motion_resize_keeps_requested_percentage_on_every_edge(workspace, side):
    async with workspace.app(size=(51, 27)) as ui:
        app, pilot = ui.textual
        bar = app.workspace_chrome.channels
        app.sidebar_layout.move(bar.placement_identity, side)
        app.sidebar_layout.resize(bar.placement_identity, 40)
        bar.reveal()
        app.workspace_chrome.refresh_layout()
        await ui.step()
        handle = bar.query_one(SidebarResizeHandle)
        before = bar.region
        assert await pilot.click(handle)
        await ui.step()
        assert bar.placement.extent_percent == 40
        assert bar.region == before
        assert not handle._gesture.holds_pointer and app.mouse_captured is None


@pytest.mark.parametrize("side", SidebarEdge.members_with(HeightSidebarEdge))
async def test_dragging_the_band_splitter_shares_the_band_and_only_the_first_bar_carries_it(workspace, side):
    async with workspace.app(size=(120, 40)) as ui:
        app, pilot = ui.textual
        channels = app.workspace_chrome.channels
        thread = app.selected_session.thread_sidebar
        channels.reveal()
        thread.reveal()
        app.sidebar_layout.move(channels.placement_identity, side)
        app.sidebar_layout.move(thread.placement_identity, side)
        app.workspace_chrome.refresh_layout()
        await ui.step()
        first, second = sorted((channels, thread), key=lambda bar: bar.region.x)
        handle = first.split_handle
        assert handle.display and not second.split_handle.display
        assert handle.region.right == first.region.right == second.region.x, (handle.region, first.region, second.region)
        x, y = handle.region.x, handle.region.y + 2
        assert await pilot.mouse_down(handle, offset=(0, 2))
        assert not app.screen._selecting, "The splitter started a text selection"
        await pilot.hover(offset=(x + 12, y))
        await pilot.mouse_up(offset=(x + 12, y))
        await ui.step()
        assert app.sidebar_layout.split(side) == 60
        assert first.region.width == 72 and second.region.x == 72, (first.region, second.region)
        assert not handle._gesture.holds_pointer and app.mouse_captured is None
        handle.focus()
        await ui.press("left")
        assert app.sidebar_layout.split(side) == 59
        # Past the narrowest bar the store keeps "as small as it goes"; the next move
        # starts from the drawn bar, so the handle answers at once, with no dead zone.
        app.sidebar_layout.set_split(side, 0)
        app.workspace_chrome.refresh_layout()
        await ui.step()
        assert first.region.width == HeightSidebarEdge.cross_minimum
        x = handle.region.x
        assert await pilot.mouse_down(handle, offset=(0, 2))
        await pilot.hover(offset=(x + 12, y))
        await pilot.mouse_up(offset=(x + 12, y))
        await ui.step()
        assert first.region.width == HeightSidebarEdge.cross_minimum + 12, first.region
        app.sidebar_layout.move(thread.placement_identity, side.opposite())
        app.workspace_chrome.refresh_layout()
        await ui.step()
        assert not channels.split_handle.display and not thread.split_handle.display


async def test_a_click_on_the_resize_handle_toggles_the_controls_and_a_drag_does_not(workspace):
    """Clicking the handle hides the placement buttons and the extent slider, and a second
    click shows them; dragging it only resizes."""
    async with workspace.app(size=(120, 40)) as ui:
        app, pilot = ui.textual
        bar = app.workspace_chrome.channels
        await ui.step()
        handle = bar.query_one(SidebarResizeHandle)
        controls = bar.layout_controls
        assert controls.display
        for shown in (False, True):
            assert await pilot.click(handle, offset=(0, 3))
            await ui.step()
            assert controls.display is shown and not handle._gesture.holds_pointer
        start, y = handle.region.x, handle.region.y + 3
        assert await pilot.mouse_down(handle, offset=(0, 3))
        await pilot.hover(offset=(start + bar.placement.side.sign * 6, y))
        await pilot.mouse_up(offset=(start + bar.placement.side.sign * 6, y))
        await ui.step()
        assert controls.display, "A drag resizes without hiding the controls"


@pytest.mark.parametrize("side", SidebarEdge.members_with(WidthSidebarEdge))
async def test_drag_to_the_wall_folds_and_the_strip_reopens_or_drags_open(workspace, side):
    """Both grips hold one extent: the handle let go at the wall folds the pane and keeps the
    extent it had before the drag; a click on the strip reopens it there; the folded strip
    dragged outward opens the pane as far as the pointer went."""
    async with workspace.app(size=(120, 40)) as ui:
        app, pilot = ui.textual
        bar = app.workspace_chrome.channels
        app.sidebar_layout.move(bar.placement_identity, side)
        app.sidebar_layout.resize(bar.placement_identity, 40)
        bar.reveal()
        app.workspace_chrome.refresh_layout()
        await ui.step()
        handle = bar.query_one(SidebarResizeHandle)
        toggle = bar.query_one(SideBarToggle)
        y = handle.region.y + 3
        start = handle.region.x
        wall = 0 if side.sign > 0 else 119
        assert await pilot.mouse_down(handle, offset=(0, 3))
        await pilot.hover(offset=(start - side.sign * 10, y))
        await ui.step()
        assert not bar.collapsed and bar.placement.extent_percent < 40, bar.placement
        await pilot.hover(offset=(wall, y))
        await pilot.mouse_up(offset=(wall, y))
        await ui.step()
        assert bar.collapsed and bar.placement.extent_percent == 40, bar.placement

        assert await pilot.click(toggle)
        await ui.step()
        assert not bar.collapsed and bar.placement.extent_percent == 40, bar.placement
        assert await pilot.click(toggle)
        await ui.step()
        assert bar.collapsed

        strip = toggle.region
        x = strip.x if side.sign > 0 else strip.right - 1
        assert await pilot.mouse_down(toggle, offset=(x - strip.x, 3))
        await pilot.hover(offset=(x + side.sign * 36, strip.y + 3))
        await pilot.mouse_up(offset=(x + side.sign * 36, strip.y + 3))
        await ui.step()
        assert not bar.collapsed and bar.placement.extent_percent == 30, bar.placement
