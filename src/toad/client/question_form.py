"""The form a question a thread asks is answered through, and the answer it makes.

A question is answered only by the person, through this form: nothing is chosen until they choose
it, closing the form answers nothing, and the whole of what is asked is in front of them."""

from __future__ import annotations

from abc import abstractmethod
from dataclasses import replace
from typing import Self

from acp.schema import ElicitationSchema
from agent_comms.execution.questions import (
    Answer,
    CancelledAnswer,
    FilledAnswer,
    FormQuestion,
    PermissionQuestion,
    Question,
    SelectedAnswer,
)
from agent_comms.transport.asked_questions import AskedQuestion
from agent_comms.transport.tools.sidebar import CommsAnswerQuestionTool
from formbridge.forms.declared_fields import DeclaredViews

from toad.client.interactive_dialog import (
    DialogOption,
    DialogSpec,
    SingleSelectDialogField,
)


LEFT_TO_TERMINAL = "Answer there instead"
"""Declining the form: the asker is told nothing was chosen, and its own terminal decides."""


class QuestionForm(DeclaredViews):
    """How one kind of question is asked of the person. A member declares the question it shows."""

    def __init__(self, question: Question) -> None:
        self.question = question

    @classmethod
    def of(cls, question: Question) -> Self:
        return cls.showing(type(question).__mro__)(question)

    @property
    @abstractmethod
    def summary(self) -> str:
        """The question as one line."""

    @abstractmethod
    def spec(self, asker: str) -> DialogSpec:
        """The dialog the question is answered in, naming the thread that asks."""

    @abstractmethod
    def answer(self, values: dict[str, object]) -> Answer:
        """The answer the filled dialog makes."""


class PermissionForm(QuestionForm, shows=(PermissionQuestion,)):
    """May the thread do this: its options, none of them chosen for the person."""

    choice = "option"

    @property
    def summary(self) -> str:
        return self.question.title

    def spec(self, asker: str) -> DialogSpec:
        question = self.question
        return DialogSpec(
            title=f"{asker}: {question.title}", message=question.body, decline_label=LEFT_TO_TERMINAL,
            fields=(SingleSelectDialogField(
                name=self.choice, title=question.title, default=None, allow_other=False,
                options=tuple(DialogOption(option.label, str(option.id)) for option in question.options)),))

    def answer(self, values: dict[str, object]) -> Answer:
        chosen = values[self.choice]
        return SelectedAnswer(next(option.id for option in self.question.options if str(option.id) == chosen))


class FilledForm(QuestionForm, shows=(FormQuestion,)):
    """A form the thread asks to be filled in, drawn from its own schema."""

    @property
    def summary(self) -> str:
        return self.question.message

    def spec(self, asker: str) -> DialogSpec:
        return replace(DialogSpec.from_elicitation(
            f"{asker}: {self.question.message}", ElicitationSchema.model_validate(self.question.schema())),
            decline_label=LEFT_TO_TERMINAL)

    def answer(self, values: dict[str, object]) -> Answer:
        return FilledAnswer(content=dict(values))


class AskedForm:
    """One open question of a thread with the dialog it is answered in. The dialog's object is
    what a view withdraws when the question is settled elsewhere."""

    def __init__(self, asked: AskedQuestion, asker: str) -> None:
        self.asked = asked
        self.form = QuestionForm.of(asked.question)
        self.spec = self.form.spec(asker)

    def request(self, answer: Answer) -> CommsAnswerQuestionTool:
        return CommsAnswerQuestionTool(question_id=self.asked.question_id, answer=answer)

    def accepted(self, values: dict[str, object]) -> CommsAnswerQuestionTool:
        return self.request(self.form.answer(values))

    def declined(self) -> CommsAnswerQuestionTool:
        return self.request(CancelledAnswer())
