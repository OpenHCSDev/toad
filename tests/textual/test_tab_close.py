"""Textual-facing: tab closing. A tab's logical lifetime ends without removing its saved thread."""
from dataclasses import dataclass

from agent_comms.execution.launch_root import LaunchRoot
from support.applications import record_notifications

from toad.client.connection import FailedObservation
from toad.client.connection_retry import UnselectedRoute
from toad.client.local_connection import LocalCoreConnection
from toad.core.events import ObservedServiceChanged
from toad.client.tab_identity.kinds import MailboxTab
from toad.settings_schema import SETTINGS
from toad.widgets.session_tabs import SessionTabClose


@dataclass
class ObservationChanges:
    count: int = 0

    def received(self, event, subscription):
        self.count += 1


async def test_closing_a_tab_keeps_its_thread_and_reports_no_error(workspace):
    threads = [workspace.thread(name, title=name) for name in ("first", "second")]
    root = str(workspace.roots.wire)
    with LaunchRoot.from_path(root).selected():
        async with workspace.app(size=(120, 40), session=False) as ui:
            app, pilot = ui.textual
            record_notifications(app)

            def failure(error):
                return FailedObservation(error, UnselectedRoute(), access=app.coordination_access)

            assert failure(ValueError("same")) == failure(ValueError("same"))
            assert failure(ValueError("same")) != failure(RuntimeError("same"))
            missing = failure(OSError(2, "missing", "one"))
            assert missing == failure(OSError(2, "missing", "one"))
            assert missing != failure(OSError(2, "missing", "two"))
            assert missing.failed(OSError(2, "missing", "one"), UnselectedRoute()) is missing

            access = app.coordination_access
            if access.route_task is not None:
                await access.route_task
            changes = ObservationChanges()
            # The app's connection owns its root, so a process-selected root no longer
            # reaches it. A root that is a file can never open, so the access a connection
            # to it builds fails through its own open_current every time; Observation.adopt
            # keeps the first failure when the next one equals it. No mocks.
            unopenable = workspace.project / "other-root"
            unopenable.write_text("")
            other = LocalCoreConnection(unopenable).open_access(app)
            with other.events.subscribe(ObservedServiceChanged, changes.received):
                failed = await other.preparation.run_thread(other.open_current)
                repeated = await other.preparation.run_thread(other.open_current)
                await ui.step()
                assert isinstance(failed, FailedObservation)
                assert failed == repeated and failed is repeated
                assert changes.count == 1
            await access.route_changed()

            app.saved_settings.set(SETTINGS.sidebar.show_stopped, True)
            modes = []
            for thread in threads:
                owner = thread.incarnation
                identity = MailboxTab(owner, root)
                entry = await identity.restore(app.session_navigation)
                await app.session_navigation.open(entry)
                modes.append(identity.mode_name)
                await app.selected_session.wait_content_ready()
            first, second = modes
            await ui.until(lambda: "second" in app.coordination_access.observation.sidebar.threads.rows,
                           why="both saved threads to appear in the thread list")

            async def close_selected(mode):
                closing_view = app.workspace_sessions.views[mode]
                app.screen.query_one(f"#close-{mode}", SessionTabClose).focus()
                await ui.press("enter")
                await ui.until(lambda: not closing_view.is_attached,
                               why="the closed tab's view to finish removal")
                await ui.step()
                assert app.selected_mode == first
                assert [entry.mode for entry in app.session_navigation.members] == [first]
                assert workspace.comms.registry.require("second").incarnation == threads[1].incarnation
                assert "second" in app.coordination_access.observation.sidebar.threads.rows
                errors = [str(notification.message) for notification in app._notifications
                          if notification.severity == "error"]
                assert not errors, "\n".join(errors)

            await close_selected(second)
            history = await ui.open_direct("second", actor="first", owner=first)
            await close_selected(history)
