"""Textual-facing: a thread's bar lists what the thread heads: a question the thread asks, its runs,
and its own channel with its subagents, as the sidebar draws a channel. Questions are answered from the bar."""

from functools import partial

from agent_comms.execution.process_identity import ProcessIdentity
from agent_comms.execution.questions import (
    AllowOnceOption,
    PermissionOptionId,
    PermissionQuestion,
    QuestionOption,
    RejectOnceOption,
)
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.threads import NativeThread, SubagentThread
from agent_comms.transport.asked_questions import AskedQuestions, AskingCall
from agent_comms.transport.background_runs import BackgroundRunStore, ShellRun

from toad.client.tab_identity.kinds import MailboxTab
from toad.screens.main import MainScreen
from toad.widgets.channel_activity import ThreadChannel
from toad.widgets.session_details import SessionDetails
from toad.widgets.session_details import (
    BranchGroupRow,
    BranchTree,
    QuestionRow,
    RunRow,
)

ALLOW = PermissionOptionId("allow")
PERMISSION = PermissionQuestion(title="Run the tests", body="pytest -q", call_id="c", options=(
    QuestionOption(id=ALLOW, label="Allow once", kind=AllowOnceOption()),
    QuestionOption(id=PermissionOptionId("deny"), label="Deny", kind=RejectOnceOption())))


async def thread_tab(workspace, ui):
    comms = workspace.comms
    owner = comms.registry.declare(NativeThread("owner", frozenset(), Checkout(workspace.project)))
    comms.registry.register_child("helper", "owner", SubagentThread, comms.goals)
    runs = BackgroundRunStore.of(comms)
    run = ShellRun.launched(runs.log_directory, owner.incarnation, "sleep 70", 90)
    runs.record(run.run_id).replace(run)
    root = str(comms.root)
    await ui.app.session_navigation.new(
        MailboxTab(owner.incarnation, root),
        partial(MainScreen.from_thread, owner.worktree, root, owner.incarnation),
        original=(root, owner.incarnation))
    details = ui.conversation.query_one(SessionDetails)
    await ui.until(lambda: details.branch, why="the thread's branch")
    return owner, details, details.query_one(BranchTree)


def kinds(tree: BranchTree) -> list[type]:
    return [type(row) for row in tree.children if not row.is_leaving]


async def test_the_bar_lists_what_the_thread_heads_and_groups_open_and_close(workspace):
    async with workspace.app(size=(110, 45)) as ui:
        owner, details, tree = await thread_tab(workspace, ui)
        details.collapsed = False
        await ui.until(lambda: kinds(tree) == [BranchGroupRow, RunRow], why="the run")
        await ui.until_shows("sleep 70")

        runs = tree.query_one(BranchGroupRow)
        runs.activate()
        assert kinds(tree) == [BranchGroupRow]
        runs.activate()
        assert kinds(tree) == [BranchGroupRow, RunRow]


async def test_the_bar_holds_the_threads_own_channel_as_the_sidebar_draws_one(workspace):
    async with workspace.app(size=(110, 45)) as ui:
        owner, details, tree = await thread_tab(workspace, ui)
        details.collapsed = False
        channel = details.query_one(ThreadChannel)
        await ui.until(lambda: list(channel.groups) == ["##owner"], why="its own channel")
        group = channel.groups["##owner"]
        assert not group.expanded, "one compact row until opened"
        group.row.header_group.toggle_members()
        await ui.until(lambda: set(group.rows) == {"owner", "helper"}, why="the thread and its subagent")
        listed = ui.app.workspace_chrome.channels.roster.groups
        assert not [name for name in listed if name.startswith("##")], "listed only under its thread"


async def test_a_question_is_shown_first_and_answered_only_by_the_person(workspace):
    async with workspace.app(size=(110, 45)) as ui:
        owner, details, tree = await thread_tab(workspace, ui)
        questions = AskedQuestions(workspace.comms)
        asked = questions.ask(owner.incarnation, AskingCall(tool="Bash", tool_input={}), PERMISSION,
                              ProcessIdentity.current())
        details.branch_observation.invalidate()
        await ui.until(lambda: kinds(tree)[:1] == [QuestionRow], why="the question heads the branch")
        assert "Run the tests" in str(details.title), "the closed bar says what is asked"

        tree.query_one(QuestionRow).activate()
        dialog = ui.conversation.prompt.interactive_dialog
        assert dialog.dialog_values == {"option": None}, "nothing is chosen for the person"
        assert not dialog.commit_dialog()
        dialog.cancel_dialog()
        assert questions.open_for(owner.incarnation), "closing the form answers nothing"

        tree.query_one(QuestionRow).activate()
        dialog.pick_quick_option("option", ALLOW)
        await ui.until(lambda: not questions.open_for(owner.incarnation), why="the answer")
        await ui.until(lambda: QuestionRow not in kinds(tree), why="the answered question's row goes")
        assert questions.await_answer(asked).option_id == ALLOW


async def test_a_question_settled_elsewhere_closes_its_form(workspace):
    async with workspace.app(size=(110, 45)) as ui:
        owner, details, tree = await thread_tab(workspace, ui)
        questions = AskedQuestions(workspace.comms)
        asked = questions.ask(owner.incarnation, AskingCall(tool="Bash", tool_input={}), PERMISSION,
                              ProcessIdentity.current())
        details.branch_observation.invalidate()
        await ui.until(lambda: QuestionRow in kinds(tree), why="the question")
        tree.query_one(QuestionRow).activate()
        dialog = ui.conversation.prompt.interactive_dialog
        assert dialog.dialog_open
        questions.withdraw(asked)
        details.branch_observation.invalidate()
        await ui.until(lambda: not dialog.dialog_open, why="the form closes")


async def test_a_tab_closed_with_a_form_open_closes_and_answers_nothing(workspace):
    async with workspace.app(size=(110, 45)) as ui:
        owner, details, tree = await thread_tab(workspace, ui)
        questions = AskedQuestions(workspace.comms)
        questions.ask(owner.incarnation, AskingCall(tool="Bash", tool_input={}), PERMISSION,
                      ProcessIdentity.current())
        details.branch_observation.invalidate()
        await ui.until(lambda: QuestionRow in kinds(tree), why="the question")
        tree.query_one(QuestionRow).activate()
        assert ui.conversation.prompt.interactive_dialog.dialog_open
        await ui.close_tab(ui.selected_tab)
        assert questions.open_for(owner.incarnation)


async def test_the_bar_follows_its_thread_through_a_rename(workspace):
    async with workspace.app(size=(110, 45)) as ui:
        owner, details, tree = await thread_tab(workspace, ui)
        details.collapsed = False
        channel = details.query_one(ThreadChannel)
        await ui.until(lambda: list(channel.groups) == ["##owner"], why="its own channel")
        workspace.comms.registry.rename("owner", "renamed")
        await ui.until(lambda: list(channel.groups) == ["##renamed"], why="its channel under the new name")
        questions = AskedQuestions(workspace.comms)
        questions.ask(workspace.comms.registry.require("renamed").incarnation,
                      AskingCall(tool="Bash", tool_input={}), PERMISSION, ProcessIdentity.current())
        await ui.until(lambda: kinds(tree)[:1] == [QuestionRow], why="what it asks after the rename")


async def test_the_bars_search_narrows_the_threads_and_closing_the_channel_clears_it(workspace):
    async with workspace.app(size=(110, 45)) as ui:
        owner, details, tree = await thread_tab(workspace, ui)
        details.collapsed = False
        channel = details.query_one(ThreadChannel)
        await ui.until(lambda: list(channel.groups) == ["##owner"], why="its own channel")
        group = channel.groups["##owner"]
        assert not channel.search.display, "nothing to search while the channel is closed"
        group.toggle_members()
        await ui.until(lambda: set(group.rows) == {"owner", "helper"}, why="its members")
        await ui.until(lambda: channel.search.display, why="the search")
        channel.search.value = "help"
        await ui.until(lambda: set(group.rows) == {"helper"}, why="the matching member alone")
        workspace.comms.registry.register_child("helper-two", "owner", SubagentThread, workspace.comms.goals)
        workspace.comms.registry.register_child("other", "owner", SubagentThread, workspace.comms.goals)
        await ui.until(lambda: set(group.rows) == {"helper", "helper-two"}, why="a new match joins, a non-match does not")
        group.toggle_members()
        await ui.until(lambda: not channel.search.value and not channel.search.display, why="closing clears it")
