"""An agent session's settings page, in the real Qt client with a scripted ACP agent."""

from support.qt_client import walk


def test_an_agent_sessions_settings_page_draws_its_offer_and_a_pick_reaches_the_agent(workspace):
    """Qt lists the TUI's Session settings page for an agent session; picking the second
    model sends it to the agent, which records it, and the page shows what the agent reports."""
    walk(workspace, "session_settings")
