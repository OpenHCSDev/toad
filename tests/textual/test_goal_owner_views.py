"""Textual-facing: goal bar standby row, goal edit screen and goal details screen as Textual widgets over a scripted goal owner."""

from agent_comms.execution.acp_extension import GoalChangedUpdate
from support.goal_controls import goal_control
import asyncio
from dataclasses import replace

import pytest

from agent_comms.planning.goal_actions import ClearGoalAction, RetryGoalAction
from python_introspect.nominal.field_codec import FieldCodec, MalformedRecord
from agent_comms.nominal.field_codec import AttemptId, TurnId
from agent_comms.planning.goal_ledger import FailedTurnEvidence
from agent_comms.planning.goal_history import (
    RecordedGoalHistory, RecordedGoalRevision, BaselineRevision, TransitionRevision, ObservedGapRevision,
)
from agent_comms.planning.goal_presentation import (
    GoalWaitTarget,
    IdleGoalExecution,
    PausedExecution,
    RunnableExecution,
    StandbyExecution,
)
from agent_comms.planning.goal_states import PausedGoal
from agent_comms.planning.goals import (
    Goal,
    NoGoal,
)
from agent_comms.projects.checkouts import Checkout
from agent_comms.registry.thread_identity import RecordedThreadIncarnation
from agent_comms.execution.turn_failure import NativeChildSignaled

from support.goals import ScriptedGoalOwner, bound_mentions, published_goal
from support.agents import RecordedEvents
from support.textual_steps import channel_roster
from toad.core.events import CommsUpdated
from toad.goal_interactions.controls import (
    ClearInteraction,
    EditInteraction,
    HistoryInteraction,
)
from toad.navigation_target import SelectTarget
from toad.screens.goal_details import GoalDetails
from toad.widgets.conversation import GoalEdit, GoalEditButton, GoalEditError, GoalSave
from toad.command_catalog import CommandCatalog
from toad.widgets.goal_bar import GoalBar


def goal_owner(workspace, app):
    goal = bound_mentions(published_goal("Coordinate with @peer", "stable-goal", progress="Keep evidence", revision=4),
                          workspace.thread("goal-owner"), workspace.comms.registry.snapshot())
    execution = StandbyExecution(goal.id, (GoalWaitTarget(RecordedThreadIncarnation("peer", 1.0)),), ())
    baseline = replace(goal, text="HISTORICAL_OBJECTIVE", revision=1)
    transitioned = replace(goal, revision=2)
    history = RecordedGoalHistory((
        RecordedGoalRevision(sequence=1, kind=BaselineRevision, observed_at=1000.0, before=NoGoal(),
                             after=baseline),
        RecordedGoalRevision(sequence=2, kind=TransitionRevision, observed_at=1001.0,
                             before=baseline, after=transitioned),
        RecordedGoalRevision(sequence=3, kind=ObservedGapRevision, observed_at=1002.0,
                             before=transitioned, after=goal),
    ), (FailedTurnEvidence(
        attempt_id=AttemptId.mint(), goal_id=goal.id, generation=3, owner="goal-owner", owner_created_at=1.0,
        worktree=Checkout("/work"), claim_generation=1, turn_generation=1, goal_revision=4, turn_id=TurnId.mint(),
        failure=NativeChildSignaled,
    ),))
    owner = ScriptedGoalOwner.owning(app, goal, execution, history=history)
    owner.reject = True
    return owner


async def shown_goal(workspace, ui):
    workspace.thread("peer")
    await channel_roster(ui, "#all")
    owner = goal_owner(workspace, ui.app)
    ui.attach_agent(owner)
    screen = ui.app.selected_session
    await workspace.bind(screen, "goal-owner")
    view = ui.conversation
    view.goal_display = owner.goal
    view.goal_execution = owner.execution
    view.prompt.text = "Composer draft stays"
    bar = view.query_one(GoalBar)
    status = bar.execution_text
    await ui.until(lambda: status.is_mounted and bar.execution_row.display, why="the standby row")
    return owner, view, bar, status


async def refresh_goal(ui, view):
    await view.goal_observation.refresh()
    await ui.step()


async def test_standby_row_names_the_waited_peer_and_mentions_navigate(workspace):
    async with workspace.app(size=(100, 35)) as ui:
        owner, view, bar, status = await shown_goal(workspace, ui)
        assert "Standby" in str(status.render()) and "@peer" in str(status.render())
        original = ui.selected_tab
        await ui.until_shows("Coordinate with @peer")
        await ui.until(lambda: ui.link_at("@peer", occurrence=1) is not None,
                       why="the observed goal mention becomes a navigation link")
        opened = RecordedEvents()
        subscription = bar.summary.core_publications.subscribe(SelectTarget, opened.receive)
        assert await ui.pilot.click(bar.summary, offset=(bar.summary.goal_text.index("@peer"), 0))
        await ui.step()
        await ui.until(lambda: bool(opened), why="the clicked goal mention emits its target")
        assert opened[-1].target.name == "peer"
        subscription.close()
        await ui.until(lambda: ui.app.selected_session.thread_identity.thread_name() == "peer",
                       why="the goal mention opens the named peer")
        await ui.select_tab(original)
        assert view.prompt.text == "Composer draft stays"


async def test_standby_is_never_inferred_from_the_goal_text_or_a_paused_goal(workspace):
    async with workspace.app(size=(100, 35)) as ui:
        owner, view, bar, status = await shown_goal(workspace, ui)
        standby_execution = owner.execution
        owner.execution = RunnableExecution(owner.goal.id)
        await refresh_goal(ui, view)
        await ui.until(lambda: not bar.execution_row.display, why="the standby row hidden when the owner says runnable")
        active_goal = owner.goal
        pause = PausedGoal()
        owner.goal = replace(owner.goal, state=pause)
        owner.execution = PausedExecution(owner.goal.id, pause.source)
        await refresh_goal(ui, view)
        await ui.until(lambda: not bar.execution_row.display, why="the owner's paused execution")
        owner.goal = active_goal
        owner.execution = standby_execution
        await refresh_goal(ui, view)
        await ui.until(lambda: bar.execution_row.display, why="the standby row back")


async def test_rejected_goal_edit_keeps_the_draft_and_the_retry_is_accepted(workspace):
    async with workspace.app(size=(100, 35)) as ui:
        app, pilot = ui.textual
        owner, view, bar, status = await shown_goal(workspace, ui)
        await ui.until_shows("Edit")
        await pilot.click(goal_control(bar, EditInteraction))
        await ui.until(lambda: isinstance(app.screen, GoalEdit), why="the goal editor")
        editor = app.screen
        editor.query_one(GoalSave).active_effect_duration = 0
        # The editor offers the sidebar's threads when it opens, and follows the sidebar while
        # it is open: a thread declared now is offered too. (Read once when it opened, the
        # candidates were empty whenever the sidebar had not answered yet.)
        def offered() -> set[str]:
            return {candidate.name for candidate in editor.editor.mention_candidates}
        await ui.until(lambda: "peer" in offered(), why="the sidebar's threads offered when the editor opens")
        workspace.thread("latecomer")
        await ui.until(lambda: "latecomer" in offered(), why="a thread declared after the editor opened")
        editor.editor.text = "Ask @pe"
        editor.editor.prompt_text_area.move_cursor((0, 7))
        editor.editor.refresh_mentions(force=True)
        assert editor.editor._options[0].name == "peer"
        editor.editor.accept_mention()
        assert editor.editor.text == "Ask @peer "
        await ui.step()
        await pilot.click(GoalSave)
        await ui.until(lambda: "Goal changed" in str(editor.query_one(GoalEditError).render()),
                       why="the rejection message in the editor")
        assert app.screen is editor
        assert view.goal_display.snapshot.text == "Coordinate with @peer"
        assert editor.editor.text == "Ask @peer ", "Rejected edit keeps user's draft"
        owner.reject = False
        await pilot.click(GoalSave)
        await ui.until(lambda: not isinstance(app.screen, GoalEdit), why="the editor closed after acceptance")
        await ui.until(lambda: view.goal_display.snapshot.revision == 5, why="the edited goal shown")
        assert view.goal_display.snapshot.id == "stable-goal"
        assert owner.requests == [("edit", ("stable-goal", 4, "Ask @peer"))] * 2
        assert view.prompt.text == "Composer draft stays"


async def test_goal_editor_cannot_close_while_its_save_is_in_flight(workspace):
    started, release = asyncio.Event(), asyncio.Event()

    async def save(text):
        started.set()
        await release.wait()

    async with workspace.app(size=(100, 35)) as ui:
        editor = GoalEdit(published_goal("Keep objective", "saving-goal"),
                          project=Checkout(workspace.project), on_save=save)
        await ui.app.push_screen(editor)
        worker = ui.app.run_worker(editor.save("Updated objective"))
        await started.wait()
        await ui.press("escape")
        assert ui.app.screen is editor and editor.saving
        await ui.pilot.click(next(button for button in editor.query(GoalEditButton) if not isinstance(button, GoalSave)))
        await ui.step()
        assert ui.app.screen is editor and editor.saving
        release.set()
        await worker.wait()
        await ui.until(lambda: ui.app.screen is not editor,
                       why="the accepted save closes its editor")


async def test_goal_history_lists_earlier_revisions(workspace):
    async with workspace.app(size=(100, 35)) as ui:
        app, pilot = ui.textual
        owner, view, bar, status = await shown_goal(workspace, ui)
        await ui.until_shows("History")
        await pilot.click(goal_control(bar, HistoryInteraction))
        await ui.until(lambda: isinstance(app.screen, GoalDetails), why="the goal details screen")
        for text in ("HISTORICAL_OBJECTIVE", "baseline", "transition", "observed gap",
                     "Attempt 3 · revision 4 · native child signaled"):
            await ui.until_shows(text)
        await ui.press("escape")
        assert view.prompt.text == "Composer draft stays"


@pytest.mark.parametrize("command, expected_action", (
    ("", ClearGoalAction),
    ("/goal retry", RetryGoalAction),
))
async def test_refused_goal_control_preserves_owner_state_and_composer(workspace, command, expected_action):
    async with workspace.app(size=(100, 35), notifications=True) as ui:
        owner, view, bar, _status = await shown_goal(workspace, ui)
        original = owner.goal
        async with ui.reporting_error():
            if command:
                assert await CommandCatalog.execute(command, view)
            else:
                clear = goal_control(bar, ClearInteraction)
                assert await ui.pilot.click(clear), "the real clear control must receive the click"
            await ui.until(lambda: owner.requests == [("update", expected_action)],
                           why="one goal-control request at the scripted owner")
            await ui.until_shows("Goal action failed")
        assert sum(note.title == "Goal action failed" for note in ui.app._notifications) == 1
        assert owner.goal == original
        assert view.goal_display.snapshot == original
        assert view.prompt.text == "Composer draft stays"


async def test_goal_editor_does_not_relabel_a_malformed_reply_as_a_refusal(workspace):
    async with workspace.app(size=(100, 35)) as ui:
        owner, view, _bar, _status = await shown_goal(workspace, ui)

        async def save(text):
            async def decode_reply():
                return FieldCodec.decode(Goal, {})
            await view.goal_controls.write(owner, decode_reply())

        editor = GoalEdit(owner.goal, project=Checkout(workspace.project), on_save=save)
        await ui.app.push_screen(editor)
        editor.editor.text = "Keep this draft after the bad reply"
        with pytest.raises(MalformedRecord):
            await editor.save(editor.editor.text)
        assert ui.app.screen is editor
        assert editor.editor.text == "Keep this draft after the bad reply"
        assert owner.requests == []
        assert view.goal_display.snapshot == owner.goal


async def test_owner_pushes_replace_and_then_remove_the_goal(workspace):
    async with workspace.app(size=(100, 35)) as ui:
        owner, view, bar, status = await shown_goal(workspace, ui)
        pushed = replace(owner.goal, text="Backend edited the same goal", revision=6)
        owner.goal = pushed
        owner.events.publish(CommsUpdated(GoalChangedUpdate(pushed, owner.execution), owner.session_id))
        await ui.until(lambda: view.goal_display.snapshot == pushed, why="the pushed goal")
        await ui.until(lambda: "Backend edited the same goal" in str(bar.summary.render()),
                       why="the pushed text in the bar")
        owner.goal, owner.execution = NoGoal(), IdleGoalExecution()
        owner.events.publish(CommsUpdated(GoalChangedUpdate(NoGoal(), IdleGoalExecution()), owner.session_id))
        await ui.until(lambda: view.goal_display.snapshot == NoGoal() and view.goal_execution == IdleGoalExecution(),
                       why="the goal removed")
        await ui.until(lambda: not bar.display, why="the bar hidden")
