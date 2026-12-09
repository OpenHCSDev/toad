"""A new input intent is one declaration, with inherited request/execution behavior."""
from agent_comms.execution.acp_extension import QueuePromptRequest
from toad.core import input_events
from types import SimpleNamespace
from toad import messages
from toad.conversation_submission import InputSubmission, OrdinaryInputSubmission


def test_new_case_needs_no_selector_or_caller_edit():
    class AnnotatedInputSubmission(OrdinaryInputSubmission):
        priority = 200

        @classmethod
        def matches(cls, event, view):
            return event.body.startswith('DECLARED_ANNOTATED_INPUT:')

    case = InputSubmission.from_event(input_events.UserInputSubmitted('DECLARED_ANNOTATED_INPUT:hello'), SimpleNamespace())
    assert type(case) is AnnotatedInputSubmission
    assert InputSubmission.member_named(AnnotatedInputSubmission.declared_name) is AnnotatedInputSubmission
    request = case.request
    assert isinstance(request, QueuePromptRequest)
    assert request.user_text == 'DECLARED_ANNOTATED_INPUT:hello'
    assert not request.defer_display
    assert AnnotatedInputSubmission.execute is OrdinaryInputSubmission.execute
    assert AnnotatedInputSubmission.feedback is OrdinaryInputSubmission.feedback
