"""Native sidebar controls reflect the placement owner at every declared edge."""

import pytest

from toad.sidebar_placement import HeightSidebarEdge, SidebarEdge, WidthSidebarEdge
from toad.widgets.side_bar import SideBar

from test_sidebar_layout_policy import side_by_side
from toad.widgets.sidebar_chrome import SidebarAction


@pytest.mark.parametrize("side", SidebarEdge.members_with(SidebarEdge))
async def test_arrow_clicks_follow_spatial_neighbours(workspace, side):
    async with workspace.app(size=(120, 60)) as ui:
        app, pilot = ui.textual
        channels = app.workspace_chrome.channels
        thread = app.selected_session.thread_sidebar
        channels.reveal()
        thread.reveal()
        # Vacate the destination before establishing the requested outer/inner
        # order. Moving an existing occupant to its own edge is a no-op.
        app.sidebar_layout.move(channels.placement_identity, side.opposite())
        app.sidebar_layout.move(thread.placement_identity, side.opposite())
        app.sidebar_layout.move(channels.placement_identity, side)
        app.sidebar_layout.move(thread.placement_identity, side)
        app.workspace_chrome.refresh_layout()
        # Moving a bar recomposes its controls; read them once both bars have them again.
        await ui.until(lambda: all(bar.query(SidebarAction) for bar in (channels, thread)),
                       why="both sidebars' arrow controls")

        async def click(bar: SideBar, edge) -> None:
            button = bar.query_one(f"#sidebar-{edge.declared_name}", SidebarAction)
            assert button.display and await pilot.click(button), (bar.id, edge, button.region, bar.region)
            await ui.step()

        def check_controls(bar: SideBar) -> None:
            for edge, shift in app.sidebar_layout.directions(bar.placement_identity).items():
                button = bar.query_one(f"#sidebar-{edge.declared_name}", SidebarAction)
                assert button.display == shift.available

        def check_adjacent() -> None:
            assert side_by_side(channels.region, thread.region), (side, channels.region, thread.region)

        # The arrow toward the neighbour (inward for columns, rightward along a band)
        # swaps; past the last bar it moves the bar to that edge; the own wall is blocked.
        assert channels.placement.order == 0 and thread.placement.order == 1
        check_controls(channels)
        check_controls(thread)
        check_adjacent()
        onward = side.onward()
        assert not app.sidebar_layout.directions(channels.placement_identity)[side].available, "the own wall is blocked"
        await click(channels, onward)
        assert channels.placement.side is thread.placement.side is side
        assert thread.placement.order == 0 and channels.placement.order == 1
        check_adjacent()
        await click(channels, onward.opposite())
        assert channels.placement.order == 0 and thread.placement.order == 1
        await click(thread, onward)
        assert thread.placement.side is onward and channels.placement.side is side
        await click(channels, onward)
        assert channels.placement.side is thread.placement.side is onward
        check_controls(channels)
        check_controls(thread)
        check_adjacent()

        # Float and collapse keep the same canonical peer/action policy.
        assert await pilot.click(thread.query_one("#sidebar-float", SidebarAction))
        channels.toggle(focus=False)
        await ui.step()
        check_controls(thread)
        await click(thread, onward.onward())
        assert thread.placement.side is channels.placement.side is onward
        channels.reveal()
        await ui.step()
        check_controls(channels)
        check_controls(thread)


async def test_panel_headers_follow_their_bar_through_band_swaps(workspace):
    """a-toad's installed run: after a swap in a split top band, each panel header kept the
    other bar's width, stranding its Sort control. Every swap re-measures each header to
    its own scrollport, however the first arrangement after the resize was timed."""
    from toad.sidebar_placement import TopSidebarEdge
    from toad.widgets.side_bar import PanelPicker
    from toad.widgets.sidebar_viewport import SidebarViewport, ViewportHeader

    def header_rows(bar):
        """The bar's header rows: ViewportHeader for stacked panels, PanelPicker for the menu."""
        headers = list(bar.query(ViewportHeader))
        if not headers:
            headers = list(bar.query(PanelPicker))
        return headers

    async with workspace.app(size=(140, 40)) as ui:
        app, _ = ui.textual
        channels = app.workspace_chrome.channels
        thread = app.selected_session.thread_sidebar
        channels.reveal()
        thread.reveal()
        layout = app.sidebar_layout
        layout.move(channels.placement_identity, TopSidebarEdge)
        layout.move(thread.placement_identity, TopSidebarEdge)
        layout.set_split(TopSidebarEdge, 70)
        app.workspace_chrome.refresh_layout()
        await ui.until(lambda: all(header_rows(bar) for bar in (channels, thread)), why="panel headers")

        def stranded() -> list:
            result = []
            for bar in (channels, thread):
                viewport = bar.query_one(SidebarViewport)
                expected_width = viewport.scrollable_content_region.width
                for header in header_rows(bar):
                    if header.region.width != expected_width:
                        result.append((bar.id, header.region, viewport.scrollable_content_region))
            return result

        for _ in range(6):
            layout.swap(channels.placement_identity)
            app.workspace_chrome.refresh_layout()
            await ui.step()
            await ui.step()
            assert not stranded(), stranded()


@pytest.mark.parametrize("side", SidebarEdge.members_with(HeightSidebarEdge))
@pytest.mark.parametrize("collapsed", (True, False))
def test_a_horizontal_bar_keeps_both_arrows_on_every_row(side, collapsed):
    """Horizontal toggle text stays a single centered row flanked by both arrows."""
    symbol = side.toggle_symbol(collapsed)
    rows = side.toggle_text(collapsed, "claude-laptop", side).split("\n")
    assert len(rows) == 1
    assert [row.count(symbol) for row in rows] == [2]
    assert [(row[0], row[-1]) for row in rows] == [(symbol, symbol)]


@pytest.mark.parametrize("side", SidebarEdge.members_with(WidthSidebarEdge))
@pytest.mark.parametrize("collapsed", (True, False))
def test_a_vertical_bar_keeps_an_arrow_at_each_end(side, collapsed):
    """Its strip reads downward, so its two arrows are its first and last rows."""
    symbol = side.toggle_symbol(collapsed)
    rows = side.toggle_text(collapsed, "claude-laptop", side).split("\n")
    assert (rows[0], rows[-1]) == (symbol, symbol)
    assert symbol not in "".join(rows[1:-1])
