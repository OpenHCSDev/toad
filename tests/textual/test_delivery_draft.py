"""Actual mounted compose controls preserve the draft across delivery failures."""

import pytest

from agent_comms.execution.acp_extension import (
    BackendDeliveryFailure,
    ClaimBlockedFailure,
)
from toad.client.bus_submission import TypedText


@pytest.mark.parametrize(
    "failure",
    [
        BackendDeliveryFailure("refused"),
        ClaimBlockedFailure("blocked"),
    ],
)
@pytest.mark.parametrize("draft", ["", "a newer unsent draft"])
async def test_failure_returns_only_its_text_without_overwriting_a_newer_draft(
    workspace, failure, draft
):
    workspace.thread("peer", "team")
    async with workspace.app() as ui:
        await ui.open_channel("#team", actor=workspace.viewer)
        view = ui.conversation
        await ui.write_draft(draft)
        area = view.prompt.prompt_text_area
        document = area.document
        # The view's own refusal path, as BusSubmissions takes a send back: the typed text returns.
        view.delivery_refused(failure.description, TypedText("the failed message", ()))
        # The failed text is recovered after a newer draft, as an edit of the same document.
        assert view.prompt.text == (f"{draft}\n\nthe failed message" if draft else "the failed message")
        if draft:
            assert area.document is document
