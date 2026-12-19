"""Textual-facing: changing which message categories show restyles only the affected blocks, never the whole conversation."""

from dataclasses import replace
from unittest.mock import patch

from agent_comms.execution.session_file import RegistrySessionLocation
from agent_comms.ui_model.message_category import (
    InboundCategory,
    ThinkingCategory,
    UserCategory,
    all_categories,
)
from support.journals import assistant_entry, user_entry, write_journal

from toad.client.transcript_render import TranscriptPageRenderTask
from toad.widgets.conversation import AgentThought
from toad.widgets.transcript_fragments import TEXTUAL_FRAGMENT_CLASSES
from toad.client.message_file_links import NO_PAGE_FILES
from toad.message_rows import IrcMessageStyle, MarkdownMessageStyle
from toad.client.history_state import PreparedReplacementViewportRequest
from toad.widgets.agent_response import AgentResponse
from toad.widgets.comms_chat import CommsChatView
from toad.client.reader_position import LatestPosition
from toad.widgets.transcript_history import ProjectedTranscriptHistory


async def test_category_change_does_not_restyle_the_whole_conversation(workspace):
    async with workspace.app(size=(130, 43)) as ui:
        view = ui.conversation
        await view.contents.mount(*[
            cls(f"## Record {index}\n\n" + "A paragraph of ordinary text.\n\n" * 5)
            for index in range(30) for cls in (AgentResponse, AgentThought)
        ])
        await ui.step()
        app, _ = ui.textual
        with patch.object(app, "update_styles", wraps=app.update_styles) as styles:
            for _ in range(4):
                for selected in (all_categories() - {ThinkingCategory}, all_categories()):
                    view.visible_categories = selected
                    await ui.step()
            whole_view = sum(call.args == (view,) for call in styles.call_args_list)
        assert whole_view == 0, "Category change restyled unrelated descendants"


async def test_filtering_saved_history_paints_an_older_projection_and_returns_to_the_tail(workspace):
    journal = write_journal(workspace.project / "filtered.jsonl",
        user_entry("FILTER_USER", id="user"), *(
            assistant_entry(f"SAVED_ASSISTANT_{index}", id=f"a{index}",
                            parent=f"a{index - 1}" if index else "user")
            for index in range(300)))
    workspace.comms.registry.declare(replace(
        workspace.thread("source"), session_file=RegistrySessionLocation.from_path(str(journal), workspace.comms.root)))
    async with workspace.app(size=(120, 35), resume="source") as ui:
        view = ui.conversation
        await ui.until(lambda: "SAVED_ASSISTANT_299" in ui.painted(view.window),
                       why="the saved source's tail")
        history = view.transcript.binding.history
        view.visible_categories = frozenset({UserCategory})
        view.window.release_anchor()
        view.window.scroll_home(animate=False, immediate=True)
        await ui.until(lambda: isinstance(history.filter.overlay, ProjectedTranscriptHistory)
                       and "FILTER_USER" in ui.painted(view.window),
                       why="the older filtered projection")
        projection = history.filter.overlay
        assert view in projection.ancestors
        assert "SAVED_ASSISTANT_299" not in ui.painted(view.window)

        await ui.app.coordination_access.stop_observing()
        await view.transcript.suspend()
        previous_source = history.page_source
        replacement = write_journal(workspace.project / "replacement.jsonl",
            user_entry("REPLACEMENT_FILTER_USER", id="new-user"), *(
                assistant_entry(f"REPLACEMENT_ASSISTANT_{index}", id=f"new-a{index}",
                                parent=f"new-a{index - 1}" if index else "new-user")
                for index in range(300)))
        workspace.comms.registry.declare(replace(
            workspace.comms.registry.require("source"), session_file=RegistrySessionLocation.from_path(str(replacement), workspace.comms.root)))
        page = await ui.app.preparation.run_thread(
            lambda: workspace.comms.transcripts.capture_page_read("source").read())
        prepared = await TranscriptPageRenderTask(page, TEXTUAL_FRAGMENT_CLASSES, NO_PAGE_FILES).prepared(ui.app.preparation)
        # A replacement is source work, as the app's own commit publication runs it: wait until
        # that operation releases the source, then reserve, so the two reads never overlap.
        await ui.until(lambda: history.state.accepts_source_work, why="the app's source operation to finish")
        assert await history.reserve_source_work().execute(history, lambda: history.show_newest(
            PreparedReplacementViewportRequest(LatestPosition.hold(view.window), prepared)))
        assert previous_source.closed
        assert view.visible_categories == frozenset({UserCategory})
        assert not projection.display
        history.filter.request_older()
        await ui.until(lambda: isinstance(history.filter.overlay, ProjectedTranscriptHistory)
                       and history.filter.overlay is not projection
                       and "REPLACEMENT_FILTER_USER" in ui.painted(view.window),
                       why="the next older filtered read from the replacement source")
        projection = history.filter.overlay

        view.visible_categories = all_categories()
        view.window.jump_to_latest()
        await ui.until(lambda: projection not in history.children
                       and "REPLACEMENT_ASSISTANT_299" in ui.painted(view.window),
                       why="the original tail after removing the filter")
        assert ui.failure() is None


async def test_a_style_change_rebuilds_filtered_history_and_its_next_older_read(workspace):
    workspace.thread("sender", "style")
    for index in range(240):
        workspace.comms.messaging.send("sender", "#style", f"# STYLE_ROW_{index}")
    async with workspace.app(size=(110, 30)) as ui:
        await ui.open_channel("#style", actor=workspace.viewer)
        chat = ui.app.selected_session.query_one(CommsChatView)
        await ui.until_shows("# STYLE_ROW_239")
        history = chat.message_history
        chat.visible_categories = frozenset({InboundCategory})
        chat.window.release_anchor()
        chat.window.scroll_home(animate=False, immediate=True)
        history.filter.request_older()
        await ui.until(lambda: isinstance(history.filter.overlay, ProjectedTranscriptHistory)
                       and bool(history.filter.overlay.fragments_in_range),
                       why="the original filtered older messages")
        old_source, old_projection = history.page_source, history.filter.overlay
        await history.toggle_style()
        assert old_source.closed and not old_projection.display
        assert chat.visible_categories == frozenset({InboundCategory})
        await ui.until(lambda: "STYLE_ROW_239" in ui.painted(chat.window)
                       and "# STYLE_ROW_239" not in ui.painted(chat.window),
                       why="Markdown headings to replace the literal IRC heading marker")
        history.filter.request_older()
        await ui.until(lambda: isinstance(history.filter.overlay, ProjectedTranscriptHistory)
                       and history.filter.overlay is not old_projection
                       and bool(history.filter.overlay.fragments_in_range),
                       why="the new style's filtered older messages")
        projection = history.filter.overlay
        await ui.until(lambda: history.filter.idle, why="the filtered style preparation to finish")
        first = projection.pages[0].prepared.page.before
        for _ in range(len(projection.pages[0].prepared.fragments) + 1):
            if projection.pages[0].prepared.page.before != first:
                break
            await projection.load_older()
        assert projection.pages[0].prepared.page.before != first
        assert all(isinstance(fragment.shown.style, MarkdownMessageStyle)
                   for fragment in (*history.fragments, *projection.fragments))
        assert "# STYLE_ROW_" not in ui.painted(chat.window)
        assert ui.failure() is None


async def test_the_style_setting_restyles_an_open_tab(workspace):
    """A change to the view's message-style setting switches the open tab's layout. (That a
    later toggle survives the next layout is held by the filtered-history test above.)"""
    workspace.thread("sender", "setting")
    for index in range(40):
        workspace.comms.messaging.send("sender", "#setting", f"# SETTING_ROW_{index}")
    async with workspace.app(size=(110, 30)) as ui:
        await ui.open_channel("#setting", actor=workspace.viewer)
        chat = ui.app.selected_session.query_one(CommsChatView)
        await ui.until_shows("# SETTING_ROW_39")
        history = chat.message_history
        assert isinstance(history.page_source.loader.style, IrcMessageStyle)
        chat.configuration_state.update_parameter("ui.message_style", MarkdownMessageStyle)
        await ui.until(lambda: isinstance(history.page_source.loader.style, MarkdownMessageStyle),
                       why="the setting's Markdown style drawn in the open tab")
        await ui.until(lambda: "SETTING_ROW_39" in ui.painted(chat.window)
                       and "# SETTING_ROW_39" not in ui.painted(chat.window),
                       why="Markdown headings painted")
        assert ui.failure() is None
