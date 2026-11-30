"""A question a thread asks is drawn as a form and answered only by what the person put in it."""

from agent_comms.execution.questions import (
    AllowOnceOption,
    CancelledAnswer,
    ChoiceField,
    FilledAnswer,
    FormQuestion,
    MultiChoiceField,
    PermissionOptionId,
    PermissionQuestion,
    QuestionOption,
    RejectOnceOption,
    SelectedAnswer,
    TextField,
)
from agent_comms.execution.process_identity import ProcessIdentity
from agent_comms.registry.thread_identity import RecordedThreadIncarnation
from agent_comms.transport.asked_questions import AskedQuestion, AskingCall

from toad.client.interactive_dialog import (
    DialogAccepted,
    DialogCancelled,
    DialogDeclined,
    InteractiveDialogOwner,
)
from toad.client.question_form import AskedForm

ALLOW = PermissionOptionId("allow")
PERMISSION = PermissionQuestion(title="Run the tests", body="pytest -q", call_id="c", options=(
    QuestionOption(id=ALLOW, label="Allow once", kind=AllowOnceOption()),
    QuestionOption(id=PermissionOptionId("deny"), label="Deny", kind=RejectOnceOption())))
FORM = FormQuestion(message="Which build?", fields=(
    ChoiceField("mode", "Mode", ("fast", "thorough")),
    MultiChoiceField("targets", "Targets", ("tui", "qt")),
    TextField("note", "Note", required=False)))


class Dialog(InteractiveDialogOwner):
    def __init__(self, form: AskedForm) -> None:
        self.init_dialog_owner()
        self.outcomes = []
        self.open_dialog(form.spec, self.outcomes.append)

    def present_dialog(self, spec) -> None: ...
    def clear_dialog(self) -> None: ...
    def show_dialog_errors(self, errors) -> None: ...


def asked(question) -> AskedForm:
    return AskedForm(AskedQuestion(
        question_id="q", thread=RecordedThreadIncarnation("owner", 1.0), call=AskingCall(tool="Bash", tool_input={}),
        waiter=ProcessIdentity.current(), asked_at=0.0, question=question), "owner")


def answers(form: AskedForm, outcome) -> list:
    return [request.answer for request in outcome.requests(form)]


def test_a_permission_shows_the_whole_of_what_is_asked_and_chooses_nothing():
    form = asked(PERMISSION)
    dialog = Dialog(form)
    assert "Run the tests" in form.spec.title and form.spec.message == "pytest -q"
    assert dialog.dialog_values == {"option": None}
    assert not dialog.commit_dialog() and dialog.outcomes == []
    assert dialog.pick_quick_option("option", ALLOW)
    assert answers(form, dialog.outcomes[0]) == [SelectedAnswer(option_id=ALLOW)]


def test_a_form_is_drawn_from_its_schema_and_filled():
    form = asked(FORM)
    dialog = Dialog(form)
    assert not dialog.commit_dialog() and set(dialog.dialog_errors) == {"mode", "targets"}
    dialog.set_dialog_value("mode", "thorough")
    dialog.toggle_dialog_option("targets", "tui", True)
    dialog.toggle_dialog_option("targets", "qt", True)
    assert dialog.commit_dialog()
    (answer,) = answers(form, dialog.outcomes[0])
    assert isinstance(answer, FilledAnswer)
    assert answer.content["mode"] == "thorough" and list(answer.content["targets"]) == ["tui", "qt"]


def test_closing_answers_nothing_and_declining_leaves_it_to_the_terminal():
    for question in (PERMISSION, FORM):
        form = asked(question)
        assert answers(form, DialogCancelled()) == []
        assert answers(form, DialogDeclined()) == [CancelledAnswer()]
        assert form.spec.decline_label == "Answer there instead"
    assert DialogAccepted({"mode": None}).requests(asked(FORM))[0].answer == FilledAnswer(content={})
