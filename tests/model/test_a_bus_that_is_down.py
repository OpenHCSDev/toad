"""A bus that cannot be read is asked once, and its failure stays the size it was."""

import asyncio
import traceback
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from agent_comms.coordination.errors import ReadAgain

from toad.client.connection import FailedObservation
from toad.client.connection_retry import UnselectedRoute
from toad.client.history_state import TRANSIENT_SOURCE_ERRORS
from toad.transcript_publication import TranscriptPresentation


def failed(error=None):
    return FailedObservation(error or ConnectionError("offline"), UnselectedRoute(), access=SimpleNamespace())


def frames(ask) -> int:
    with pytest.raises(ConnectionError) as caught:
        ask()
    return len(traceback.extract_tb(caught.value.__traceback__))


def test_asking_again_does_not_grow_the_failure():
    down = failed()
    asks = [frames(lambda: down.core) for _ in range(5)]
    assert len(set(asks)) == 1


def test_a_failed_observation_has_no_root_and_says_why():
    with pytest.raises(ConnectionError, match="offline"):
        failed().root


def published(error=None):
    owner, view = MagicMock(), MagicMock()
    owner.publish = AsyncMock(side_effect=error)
    return owner, view, TranscriptPresentation.published(owner, view, object)


def test_a_failed_publication_is_not_asked_again_at_once():
    owner, view, running = published(ConnectionError("offline"))
    with pytest.raises(ConnectionError):
        asyncio.run(running)
    view.call_later.assert_not_called()


@pytest.mark.parametrize("error", [None, asyncio.CancelledError()])
def test_a_finished_or_superseded_one_publishes_what_it_left(error):
    owner, view, running = published(error)
    try:
        asyncio.run(running)
    except asyncio.CancelledError:
        pass
    view.call_later.assert_called_once_with(owner.window_work_stopped, view.current_publication())


@pytest.mark.parametrize("error", [ConnectionError("offline"), ValueError("an answer it cannot read")])
def test_whatever_stopped_the_observation_a_read_is_asked_again_when_a_bus_is_observed(error):
    down = failed(error)
    for _ in range(3):
        with pytest.raises(ReadAgain) as asked:
            asyncio.run(down.read(object()))
        assert isinstance(asked.value, TRANSIENT_SOURCE_ERRORS)
        assert asked.value.__cause__ is error and error.__traceback__ is None
