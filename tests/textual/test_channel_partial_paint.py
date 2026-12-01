"""Textual-facing: read marks follow the message text the viewport has painted; scrolling the window reveals the rest."""

from agent_comms.messaging.read_basis import ChannelConversation
from formbridge.key_declarations import TextEntryMode
from support.painted_app import PaintedApp
from toad.screens.comms import MessageStyleAction

STYLE_KEY = MessageStyleAction.keys[TextEntryMode][0]


async def test_partial_viewport_marks_only_painted_text_and_scrolling_marks_the_remaining_messages(workspace):
    from toad.widgets.comms_chat import CommsChatView
    from toad.message_rows import IrcMessageStyle, MarkdownMessageStyle

    workspace.thread("peer", "team", running=True)
    comms = workspace.comms
    viewer = workspace.viewer
    rows = [comms.messaging.send("peer", "#team", f"row {i}\n" + f"body {i}\n" * 10).message for i in range(8)]
    ledger = comms.bus.reads
    snapshot = comms.registry.snapshot()
    channel = ChannelConversation("#team")

    async with workspace.app(size=(90, 24), application=PaintedApp) as ui:
        app = ui.textual[0]
        await ui.open_channel("#team", actor=viewer)
        chat = app.screen.query_one(CommsChatView)
        history, window = chat.message_history, chat.window
        await ui.until(lambda: any(row.seq in ledger.cursor(
            viewer, snapshot).for_conversation(channel) for row in rows),
            why="the first viewport to be marked")
        await history._read_worker.wait()
        in_view = {message.seq for i, message in enumerate(rows)
                   if app.has_shown(f"body {i}") or app.has_shown(f"row {i}")}
        assert 0 < len(in_view) < len(rows)
        cursor = ledger.cursor(viewer, snapshot).for_conversation(channel)
        assert all((message.seq in cursor) == (message.seq in in_view) for message in rows)
        # Address each original message through the history's own source
        # fragments; revealing its head prepares virtualized rows on demand.
        for message in reversed(rows):
            if message.seq in ledger.cursor(viewer, snapshot).for_conversation(channel):
                continue
            fragment = next(part for part in history.fragments
                            if part.message.view_key == message.view_key)
            for _ in rows:
                if history.draws_fragment(fragment):
                    break
                window.action_page_up()
                await ui.step()
                await ui.until(lambda: history.state.accepts_source_work
                               and window.reader_position.laid_out(window),
                               why="the scrolled viewport to finish preparation and layout")
            assert history.draws_fragment(fragment), f"Message {message.seq} was not prepared by paging"
            await history.reveal_message_head(fragment, lambda: True)
            history.show_fragment(fragment)
            await ui.until(lambda: message.seq in ledger.cursor(
                viewer, snapshot).for_conversation(channel),
                why=f"row {message.seq} to be marked once scrolled to")
        cursor = ledger.cursor(viewer, snapshot).for_conversation(channel)
        assert all(row.seq in cursor for row in rows)
        # A wholly read history has nothing left to mark: no further worker or route read.
        await history._read_worker.wait()
        assert all(fragment.evidence is None for fragment in history.fragments)
        completed = history._read_worker
        for _ in range(50):
            history.mark_visible()
            assert history._read_worker is completed
        window.action_scroll_end()
        await ui.until(lambda: history.state.accepts_source_work and any(
            part.message.view_key == rows[-1].view_key for part in history.drawn_fragments),
            why="the latest message prepared by End")
        # End shows the newest bottom viewport, not necessarily the first line
        # of a tall message. Reveal that head before checking style preservation.
        latest = next(part for part in history.drawn_fragments
                      if part.message.view_key == rows[-1].view_key)
        await history.reveal_message_head(latest, lambda: True)
        history.show_fragment(latest)
        await ui.until(lambda: ui.shows("row 7"), why="the newest message head")
        recorded = tuple(fragment.message.view_key for fragment in history.fragments)
        await ui.press(STYLE_KEY)
        await ui.until(lambda: isinstance(history.page_source.loader.style, MarkdownMessageStyle), why="the Markdown style")
        assert ui.shows("row 7")
        await ui.press(STYLE_KEY)
        await ui.until(lambda: isinstance(history.page_source.loader.style, IrcMessageStyle), why="the IRC style")
        assert tuple(fragment.message.view_key for fragment in history.fragments) == recorded
        cursor = ledger.cursor(viewer, snapshot).for_conversation(channel)
        assert all(row.seq in cursor for row in rows)
