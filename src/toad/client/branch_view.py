"""The thread bar's branch, whatever toolkit draws it: read as its thread's stores change, and the
questions in it answered through the view the bar belongs to."""

from __future__ import annotations

from abc import abstractmethod
from functools import partial

from agent_comms.transport.asked_questions import AskedQuestion
from agent_comms.transport.tools.sidebar import CommsAnswerQuestionTool

from toad.client.branch_source import BranchSource
from toad.client.host import OperationKind
from toad.client.interactive_dialog import DialogOutcome
from toad.client.menu_entry import MenuEntry
from toad.client.question_form import AskedForm, QuestionForm
from toad.client.subscribers import CallbackSubscription
from toad.client.thread_branch import BranchObservation
from toad.core.events import CoordinationObserved
from toad.status_thread import ObservedActivity


class QuestionAnswering(OperationKind):
    """Sends the person's answer to a question a thread asks."""


class BranchRead(OperationKind):
    """Ends a closed bar's branch read."""


class BranchView(ObservedActivity):
    """A thread's bar that also shows what the thread heads. Textual's `SessionDetails` and Qt's
    `ThreadStrip` draw it; each says whether it is on screen and draws the branch again."""

    branch: tuple[object, ...] = ()
    branch_failures: tuple[BaseException, ...] = ()
    """Why the branch could not be read; nothing once it is."""

    open_forms: tuple[AskedForm, ...] = ()
    """The question whose form is open in the view, while it is."""

    branch_observation: BranchObservation

    @property
    @abstractmethod
    def form_view(self):
        """The view whose composer opens a question's form."""

    @property
    @abstractmethod
    def head_name(self) -> str:
        """The thread as its bar names it."""

    def head_entries(self) -> tuple[MenuEntry, ...]:
        """What the head's menu offers (a held finger, or a right click): what the bar's view does
        with its thread."""
        return ()

    @property
    @abstractmethod
    def on_screen(self) -> bool:
        """Whether a change of the branch can be seen."""

    @abstractmethod
    def sync(self) -> None:
        """Draw the bar again, unless it left its view."""

    @property
    def branch_source(self) -> BranchSource:
        return self.thread.branch_source(self.coordination)

    @property
    def thread_rows(self):
        """The observed rows of the bus's threads, by name."""
        return self.coordination.observation.observed().sidebar.threads.rows

    def channel_observed(self, name: str) -> bool:
        """Whether the observation has brought a channel of the branch; the branch can name one
        first (its thread was just renamed)."""
        return name in self.coordination.observation.observed().sidebar.observation.snapshot.channel_unread

    def channel_badge(self, name: str) -> str:
        """What a channel of the branch has unread, as the sidebar's badge says it."""
        unread = self.coordination.observation.observed().sidebar.observation.channel_unread(name)
        return self.app.settings.sidebar.unread_counts.badge(unread)

    def observe_stores(self) -> None:
        """Follow the bus's stores: what the branch holds can change with no change of the thread's
        own row (a run started, a subagent ended)."""
        self.observe_core_callback(
            self.coordination.events, CoordinationObserved, self.stores_changed,
            factory=CallbackSubscription)

    def stores_changed(self, event: CoordinationObserved) -> None:
        if self.on_screen:
            self.branch_observation.invalidate()

    def show_branch(self, nodes: tuple[object, ...]) -> None:
        self.branch, self.branch_failures = nodes, ()
        for form in self.open_forms:
            if form.asked not in nodes:
                self.close_question(form)
        self.sync()

    def branch_unavailable(self, error: BaseException) -> None:
        self.branch_failures = (error,)
        self.sync()

    def asked_line(self) -> str:
        """What the thread asks the person, when it does: its bar says so while closed."""
        return next((f"? {QuestionForm.of(node.question).summary}" for node in self.branch
                     if type(node) is AskedQuestion), "")

    def open_question(self, asked: AskedQuestion) -> None:
        form = AskedForm(asked, self.head_name)
        self.open_forms = (form,)
        self.form_view.open_dialog(form.spec, partial(self.question_closed, form))

    def close_question(self, form: AskedForm) -> None:
        """The question was settled elsewhere: its form goes."""
        self.open_forms = ()
        self.form_view.retract_dialog(form.spec)

    def question_closed(self, form: AskedForm, outcome: DialogOutcome) -> None:
        self.open_forms = ()
        for request in outcome.requests(form):
            self.app.run_operation(QuestionAnswering, partial(self.send_answer, request))

    async def send_answer(self, request: CommsAnswerQuestionTool) -> None:
        source = self.branch_source
        try:
            await source.access.preparation.run_thread(source.call, request)
        except BranchObservation.errors as error:
            self.form_view.flash_error(f"Not answered: {error}")
        self.branch_observation.invalidate()

    def close_branch(self) -> None:
        """The bar leaves with its view, and so does a form open in it; a read under way ends."""
        self.open_forms = ()
        self.app.run_operation(BranchRead, self.branch_observation.close)
