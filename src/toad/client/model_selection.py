"""Toolkit-neutral searchable, recent-first model picker core shared by Textual and Qt.

`ModelSelectionCore` owns fuzzy subsequence scoring, recent-first / current-first ranking,
highlight placement across refilters, status-line formatting, and recent-choice generation
fencing; it hands each frontend its rows (`PickerRow`), which a `RowPresenter` draws.
`ThreadModelSelection` is the picker a thread tab opens in both frontends: Core's one model
catalogue for the thread, grouped by the installed CLI that lists each model, its
configuration marking the current pick, and Core's fork rule badging a pick that would fork.
A model whose pick carries options (its reasoning level, its service tier) asks for each in
the same list before the pick is made (`PickStep`). `CatalogModelField` and `CatalogChoiceSelection`
own the binding between a `ModelConfigOption` form field (`PreparedChoices`) and the picker.
Textual's `ModelSelection` / `CatalogField` and Qt's `QtModelSelection` / `QtCatalogField`
inherit these bases and supply only native widgets.
"""

from __future__ import annotations

import asyncio
import shlex
from abc import ABC, abstractmethod
from collections.abc import Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from functools import cached_property, partial
from itertools import pairwise
from time import time_ns
from typing import ClassVar, Protocol

from agent_comms.acp_extension import CoordinationChangedUpdate
from agent_comms.installer.model_listing import CatalogChoice, CatalogModel, CliModels, ModelOption
from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.registry.threads import ModelChoice as CoreModelChoice
from agent_comms.transport.tools.model_tools import (
    CommsModelCatalogTool,
    CommsModelTool,
    ModelChanged,
    NamedSubject,
)
from agent_comms.transport.tools.sidebar import CommsThreadConfigurationTool

from toad.client.command_draft import PreparedChoices
from toad.client.commands import ThreadConversationCommands
from toad.client.db import DB


def match_score(query: str, candidate: str) -> float:
    """Linear subsequence matching, with exact/prefix/substring preference."""
    if query == candidate:
        return 100
    if candidate.startswith(query):
        return 80
    if query in candidate:
        return 60
    previous = -1
    first = -1
    for character in query:
        previous = candidate.find(character, previous + 1)
        if previous == -1:
            return 0
        if first == -1:
            first = previous
    return 10 + len(query) / max(1, previous - first + 1)


class ModelChoice(Protocol):
    @property
    def value(self) -> str: ...

    @property
    def name(self) -> str: ...

    @property
    def description(self) -> str | None: ...


class HighlightPlacement(ABC):
    """Where a refilter puts the highlight."""

    @abstractmethod
    def index(self, ids: list[str | None], previous_id: str | None) -> int: ...


class ResetsHighlight(HighlightPlacement):
    """Nothing touched since the picker opened: the best match, first in the list."""

    def index(self, ids: list[str | None], previous_id: str | None) -> int:
        return 0


class KeepsHighlight(HighlightPlacement):
    """The user moved or typed: stay on their option while the filter still lists it."""

    def index(self, ids: list[str | None], previous_id: str | None) -> int:
        return ids.index(previous_id) if previous_id in ids else 0


@dataclass(frozen=True)
class RankedModel:
    """One ranked model choice ready for any frontend to render."""

    choice: ModelChoice
    is_current: bool
    is_recent: bool
    will_fork: bool = False

    @property
    def plain_label(self) -> str:
        prefix = "✓ " if self.is_current else "  "
        recent = " · recent" if self.is_recent else ""
        detail = f" · {self.choice.value}" if self.choice.value not in self.choice.name else ""
        fork_tag = " · ↪ forks" if self.will_fork else ""
        return f"{prefix}{self.choice.name}{recent}{detail}{fork_tag}"


class RowPresenter(ABC):
    """A frontend's list, filled row by row."""

    @abstractmethod
    def model_row(self, entry: RankedModel) -> None: ...

    @abstractmethod
    def heading_row(self, text: str) -> None:
        """A row naming the rows under it; nothing picks it."""


class PickerRow(ABC):
    """One row of a model picker's list."""

    @abstractmethod
    def present(self, presenter: RowPresenter) -> None: ...


@dataclass(frozen=True)
class ModelRow(PickerRow):
    entry: RankedModel

    def present(self, presenter: RowPresenter) -> None:
        presenter.model_row(self.entry)


@dataclass(frozen=True)
class HeadingRow(PickerRow):
    text: str

    def present(self, presenter: RowPresenter) -> None:
        presenter.heading_row(self.text)


class ModelSelectionCore:
    """Search, recents ranking and provider-connection contract for model pickers."""

    choice_name: str = "models"
    history_scope: str = ""

    def init_model_selection(self) -> None:
        self.recent_ids: list[str] = []
        self._open_generation = 0
        self.refilter: HighlightPlacement = ResetsHighlight()

    @property
    @abstractmethod
    def choices(self) -> Sequence[ModelChoice]: ...

    @property
    @abstractmethod
    def current(self) -> str: ...

    @property
    @abstractmethod
    def selection_active(self) -> bool: ...

    @abstractmethod
    def select_model(self, model_id: str) -> None: ...

    def forks(self, model_id: str) -> bool:
        """Whether picking ``model_id`` forks the thread; a picker with no thread forks none."""
        return False

    @abstractmethod
    def connect_provider(self) -> None: ...

    @abstractmethod
    def search_query(self) -> str: ...

    @abstractmethod
    def restart_search(self) -> None:
        """Empty the search text, without announcing a change, and type there next."""

    @abstractmethod
    def highlighted_model_id(self) -> str | None: ...

    @abstractmethod
    def begin_model_rows(self) -> RowPresenter:
        """Prepare the row presenter for a filtered model listing."""

    @abstractmethod
    def commit_model_rows(
        self,
        presenter: RowPresenter,
        highlighted_index: int | None,
        summary: str,
    ) -> None:
        """Apply presented rows, ``highlighted_index``, and ``summary`` to native widgets."""

    def present_filtered_models(
        self,
        rows: list[PickerRow],
        highlighted_index: int | None,
        summary: str,
    ) -> None:
        """Show ``rows``, the row at ``highlighted_index`` highlighted."""
        presenter = self.begin_model_rows()
        for row in rows:
            row.present(presenter)
        self.commit_model_rows(presenter, highlighted_index, summary)

    def group_rank(self, model: ModelChoice) -> int:
        """Where ``model``'s group sorts; a picker that groups nothing has one group."""
        return 0

    def rows(self, ranked: list[RankedModel]) -> list[PickerRow]:
        return [ModelRow(entry) for entry in ranked]

    def filter_models(self, placement: HighlightPlacement) -> None:
        previous_id = self.highlighted_model_id()
        ranked, summary = self.rank_models(self.search_query())
        rows = self.rows(ranked)
        highlighted = (
            rows.index(ModelRow(ranked[placement.index([entry.choice.value for entry in ranked],
                                                       previous_id)]))
            if ranked
            else None
        )
        self.present_filtered_models(rows, highlighted, summary)

    def search_changed(self) -> None:
        self.filter_models(ResetsHighlight())
        self.refilter = KeepsHighlight()

    def note_highlight_moved(self) -> None:
        self.refilter = KeepsHighlight()

    def submit(self) -> None:
        if (model_id := self.highlighted_model_id()) is not None:
            self.select_model(model_id)

    async def recent_choices(self, scope: str) -> list[str]:
        return await DB().recent_models(scope)

    def apply_recents(self, generation: int, scope: str, recent: list[str]) -> bool:
        """Apply loaded recent model IDs if the picker is still on the same open generation."""
        if (
            self.selection_active
            and generation == self._open_generation
            and scope == self.history_scope
        ):
            self.recent_ids = recent
            self.filter_models(self.refilter)
            return True
        return False

    def empty_summary(self) -> str:
        return f"No matching {self.choice_name}"

    def rank_models(self, query: str) -> tuple[list[RankedModel], str]:
        """Filter and rank `self.choices` against `query`, returning `(ranked, summary)`."""
        terms = query.casefold().split()
        recent = {model_id: index for index, model_id in enumerate(self.recent_ids)}
        models, current = self.choices, self.current
        scored = []
        for model in models:
            fields = {model.name.casefold(), model.value.casefold()}
            scores = [
                max(
                    *(match_score(term, field) for field in fields),
                    match_score(term, (model.description or "").casefold()) * 0.5,
                )
                for term in terms
            ]
            if scores and not all(scores):
                continue
            rank = recent.get(model.value, len(recent) + (model.value != current))
            scored.append((self.group_rank(model), -sum(scores), rank, model.name.casefold(),
                           model.value, model))
        scored.sort(key=lambda item: item[:5])
        ranked = [
            RankedModel(
                choice=model,
                is_current=model.value == current,
                is_recent=model.value in recent,
                will_fork=self.forks(model.value),
            )
            for *_, model in scored
        ]
        if ranked:
            ordering = "best matches" if terms else "recent first" if recent else "current first"
            summary = f"{len(ranked)} / {len(models)} {self.choice_name} · {ordering}"
        else:
            summary = self.empty_summary()
        return ranked, summary


class CatalogModelField:
    """Shared binding between a `ModelConfigOption` form field and its model picker."""

    empty_catalog_label: str = "Choose / connect a provider…"

    def catalog_parameter(self):
        return self.field.metadata(PreparedChoices).parameter

    def catalog_choices(self) -> tuple[ModelChoice, ...]:
        return tuple(
            choice for choice in self.catalog_parameter().options
            if choice.value is not None
        )

    def catalog_current(self) -> str:
        return self.catalog_parameter().choice_value(self.field.value)

    def catalog_label(self) -> str:
        current = self.catalog_current()
        return next(
            (choice.name for choice in self.catalog_parameter().options if choice.value == current),
            self.empty_catalog_label,
        )

    def apply_catalog_choice(self, value: str) -> None:
        self.send(self.catalog_parameter().editor_value(value))


class CatalogChoiceSelection(ModelSelectionCore):
    """A model selection bound to a `CatalogModelField` editor."""

    editor: CatalogModelField

    @property
    def choices(self) -> tuple[ModelChoice, ...]:
        return self.editor.catalog_choices()

    @property
    def current(self) -> str:
        return self.editor.catalog_current()


class SessionChoiceSelection(ModelSelectionCore):
    """A model selection bound to a live agent's `ModelConfigurationSetting`."""

    @abstractmethod
    def model_setting(self):
        """The session's current advertised model configuration setting."""

    @property
    def choices(self) -> tuple[ModelChoice, ...]:
        return self.model_setting().choices

    @property
    def current(self) -> str:
        return self.model_setting().current


@dataclass(frozen=True)
class ThreadModelState:
    """Core's model catalogue and configuration for one thread: each installed CLI and the
    models it lists, which pick it marks current, and which picks it badges as forking."""

    instances: tuple[CliModels, ...]
    configuration: CoordinationChangedUpdate

    @classmethod
    def read(cls, core, thread: str, *, refresh: bool = False) -> ThreadModelState:
        """Both reads Core answers for any thread, native or CLI inbox (blocking: call it off
        the frontend's loop). Core answers at once, each CLI as far as it has answered;
        ``refresh`` asks every CLI again."""
        return cls(
            core.call(CommsModelCatalogTool(thread=thread, refresh=refresh)).instances,
            core.call(CommsThreadConfigurationTool(thread=thread)),
        )

    @property
    def pending(self) -> bool:
        """Whether some CLI has not answered yet, so the picker reads again."""
        return any(cli.listing.pending() for cli in self.instances)

    def instance(self, name: str) -> CliModels:
        return next(cli for cli in self.instances if cli.name == name)

    @property
    def choices(self) -> tuple[CatalogModel, ...]:
        return tuple(self.models.values())

    @cached_property
    def models(self) -> dict[str, CatalogModel]:
        """Every model the catalogue lists, by its pick."""
        return {model.value: model for cli in self.instances for model in cli.listing.offered()}

    @cached_property
    def groups(self) -> dict[str, int]:
        """Each model's CLI, by its pick: the CLI's place in the catalogue."""
        return {model.value: index for index, cli in enumerate(self.instances)
                for model in cli.listing.offered()}

    def model(self, value: str) -> CatalogModel:
        return self.models[value]

    @property
    def current(self) -> str:
        return self.configuration.model

    @cached_property
    def forking(self) -> frozenset[str]:
        """The picks Core's one fork rule forks, asked once per model of this catalogue."""
        return frozenset(value for value in self.models
                         if FieldCodec.decode(CoreModelChoice, value).crosses_provider_from(
                             self.configuration.declared_model))

    def forks(self, model_id: str) -> bool:
        return model_id in self.forking


@dataclass(frozen=True)
class ThreadModelPick:
    """A model and the value chosen for each option a pick on it carries: Core's one model
    pick (`CommsModelTool`), each option setting the request field of its role."""

    model: CatalogModel
    options: tuple[tuple[ModelOption, str], ...] = ()

    @property
    def value(self) -> str:
        return self.model.value

    def request(self, thread: str) -> CommsModelTool:
        chosen = {plan.name: FieldCodec.decode(plan.annotation, value)
                  for option, value in self.options for plan in option.plans_in(CommsModelTool)}
        return CommsModelTool(thread=NamedSubject(thread),
                              model=FieldCodec.decode(CoreModelChoice, self.model.value), **chosen)


class PickStep(ABC):
    """What a thread's picker lists now: the catalogue's models, or one option's values."""

    @abstractmethod
    def choices(self, state: ThreadModelState) -> tuple[ModelChoice, ...]: ...

    @abstractmethod
    def current(self, state: ThreadModelState) -> str: ...

    def forks(self, state: ThreadModelState, value: str) -> bool:
        return False

    def group_rank(self, state: ThreadModelState, model: ModelChoice) -> int:
        return 0

    @abstractmethod
    def rows(self, state: ThreadModelState, ranked: list[RankedModel]) -> list[PickerRow]: ...

    @abstractmethod
    def select(self, selection: ThreadModelSelection, value: str) -> None: ...


class PickingModel(PickStep):
    """The catalogue: each CLI's heading over its models, and each CLI that listed none."""

    def choices(self, state: ThreadModelState) -> tuple[ModelChoice, ...]:
        return state.choices

    def current(self, state: ThreadModelState) -> str:
        return state.current

    def forks(self, state: ThreadModelState, value: str) -> bool:
        return state.forks(value)

    def group_rank(self, state: ThreadModelState, model: ModelChoice) -> int:
        group = state.groups[model.value]
        current_group = state.groups.get(state.current)
        return -1 if group == current_group else group

    def rows(self, state: ThreadModelState, ranked: list[RankedModel]) -> list[PickerRow]:
        """Ranking keeps each CLI's models together, so its heading goes above the first."""
        groups = [state.groups[entry.choice.value] for entry in ranked]
        rows: list[PickerRow] = []
        for (before, group), entry in zip(pairwise((-1, *groups)), ranked, strict=True):
            rows.extend(HeadingRow(cli.name) for cli in state.instances[group:group + 1]
                        if group != before)
            rows.append(ModelRow(entry))
        rows.extend(HeadingRow(f"{cli.name} · {note}") for cli in state.instances
                    for note in cli.listing.notes())
        return rows

    def select(self, selection: ThreadModelSelection, value: str) -> None:
        model = selection.model_state.model(value)
        PickingOption(ThreadModelPick(model), model.options).advance(selection)


@dataclass(frozen=True)
class PickingOption(PickStep):
    """One option of the model being picked: its values, the one it starts on marked."""

    pick: ThreadModelPick
    remaining: tuple[ModelOption, ...]

    @property
    def option(self) -> ModelOption:
        return self.remaining[0]

    def advance(self, selection: ThreadModelSelection) -> None:
        """Ask for the next option, or make the pick once none is left."""
        if not self.remaining:
            selection.choose_pick(self.pick)
            return
        selection.show_step(self)

    def choices(self, state: ThreadModelState) -> tuple[ModelChoice, ...]:
        return self.option.choices

    def current(self, state: ThreadModelState) -> str:
        return self.option.default

    def rows(self, state: ThreadModelState, ranked: list[RankedModel]) -> list[PickerRow]:
        plan, = self.option.plans_in(CommsModelTool)
        return [HeadingRow(f"{self.pick.model.name} · {plan.label}"),
                *(ModelRow(entry) for entry in ranked)]

    def select(self, selection: ThreadModelSelection, value: str) -> None:
        PickingOption(ThreadModelPick(self.pick.model, (*self.pick.options, (self.option, value))),
                      self.remaining[1:]).advance(selection)


class PickingSignIn(PickStep):
    """Connect a provider: each installed CLI, by the program that signs in to the provider
    its picks run on. The program runs where Core runs."""

    def choices(self, state: ThreadModelState) -> tuple[ModelChoice, ...]:
        return tuple(CatalogChoice(name=cli.name, value=cli.name, description=shlex.join(cli.login))
                     for cli in state.instances)

    def current(self, state: ThreadModelState) -> str:
        return ""

    def rows(self, state: ThreadModelState, ranked: list[RankedModel]) -> list[PickerRow]:
        return [HeadingRow("Connect a provider"), *(ModelRow(entry) for entry in ranked)]

    def select(self, selection: ThreadModelSelection, value: str) -> None:
        selection.show_step(PickingModel())
        selection.picking.sign_in_from(selection, selection.model_state.instance(value))


class ThreadModelSelection(ModelSelectionCore):
    """The model picker a thread tab opens, in every frontend, over a `ThreadModelState`."""

    model_state: ThreadModelState
    step: PickStep = PickingModel()
    # The thread tab that opened this picker: it reads Core, signs in and applies the pick.
    picking: ThreadModelPicking

    def catalogue_changed(self, state: ThreadModelState) -> None:
        """Core's catalogue as read again: each CLI that answered since fills in."""
        self.model_state = state
        if self.selection_active:
            self.filter_models(KeepsHighlight())

    def show_step(self, step: PickStep) -> None:
        self.step = step
        self.restart_search()
        self.filter_models(ResetsHighlight())

    def connect_provider(self) -> None:
        self.show_step(PickingSignIn())

    @property
    def choices(self) -> tuple[ModelChoice, ...]:
        return self.step.choices(self.model_state)

    @property
    def current(self) -> str:
        return self.step.current(self.model_state)

    def forks(self, model_id: str) -> bool:
        return self.step.forks(self.model_state, model_id)

    def empty_summary(self) -> str:
        if not self.choices and self.model_state.pending:
            return f"Loading {self.choice_name}…"
        return super().empty_summary()

    def group_rank(self, model: ModelChoice) -> int:
        return self.step.group_rank(self.model_state, model)

    def rows(self, ranked: list[RankedModel]) -> list[PickerRow]:
        return self.step.rows(self.model_state, ranked)

    def select_model(self, model_id: str) -> None:
        self.step.select(self, model_id)

    @abstractmethod
    def choose_pick(self, pick: ThreadModelPick) -> None:
        """Close this frontend's picker on ``pick``; `apply_thread_model_choice` applies it."""


class ThreadModelPicking(ThreadConversationCommands):
    """A thread tab's model pick, the same in every frontend and for every thread, native or
    CLI inbox: the picker opens on Core's state for the thread, and a pick goes through
    Core's comms_model, which forks a pick that crosses providers."""

    model_history_scope: str
    # How often an open picker reads Core again while some CLI has not answered.
    catalogue_follow_seconds: ClassVar[float] = 0.25

    def focus_model_choice(self) -> None:
        """`/model` and a click on the footer's model."""
        self.thread_identity.navigation_target(
            lambda thread: self.run_worker(partial(self.read_model_state, thread), group="model"),
            lambda: self.flash_error("This tab has no thread to choose a model for"))

    async def catalogue(self, thread: str, *, refresh: bool = False) -> ThreadModelState:
        return await self.app.preparation.run_thread(lambda: ThreadModelState.read(
            self.app.coordination_access.open_current().core, thread, refresh=refresh))

    async def read_model_state(self, thread: str) -> None:
        """Open on Core's catalogue as it stands, then fill each CLI in as it answers."""
        picker = self.open_model_picker(await self.catalogue(thread))
        picker.picking = self
        await self.follow_catalogue(thread, picker)

    async def follow_catalogue(self, thread: str, picker: ThreadModelSelection) -> None:
        while picker.model_state.pending and picker.selection_active:
            await asyncio.sleep(self.catalogue_follow_seconds)
            picker.catalogue_changed(await self.catalogue(thread))

    @abstractmethod
    def open_model_picker(self, state: ThreadModelState) -> ThreadModelSelection:
        """Show this frontend's picker over ``state``; a pick calls `apply_thread_model_choice`."""

    def sign_in_from(self, picker: ThreadModelSelection, cli: CliModels) -> None:
        self.run_worker(partial(self.sign_in, picker, cli), group="model-sign-in")

    async def sign_in(self, picker: ThreadModelSelection, cli: CliModels) -> None:
        """Run ``cli``'s sign-in where Core runs, then ask every CLI for its models again. A
        client that reaches Core from another machine cannot run it, and says where to."""
        command = shlex.join(cli.login)
        code = await self.app.coordination_access.connection.agent_processes.start(
            partial(self.run_sign_in, cli.login),
            partial(self.signed_in_elsewhere, command))
        if code:
            self.flash_error(f"{cli.name} sign-in ended with status {code}: {command}")
        thread = self.thread_identity.thread_name()
        picker.catalogue_changed(await self.catalogue(thread, refresh=True))
        await self.follow_catalogue(thread, picker)

    async def signed_in_elsewhere(self, command: str, reason: str) -> int:
        self.flash_error(f"{reason} Sign in there: {command}")
        return 0

    def sign_in_command(self, command: tuple[str, ...]) -> tuple[str, ...]:
        """Adapt ``command`` for the frontend's execution surface."""
        return command

    def sign_in_context(self) -> AbstractContextManager[object]:
        """Context around running ``command`` (e.g. suspending the terminal UI)."""
        return nullcontext()

    async def run_sign_in(self, command: tuple[str, ...]) -> int:
        """Run a sign-in program on this machine, where Core runs, for the person to answer;
        its exit status."""
        with self.sign_in_context():
            return await self.run_program(self.sign_in_command(command))

    @staticmethod
    async def run_program(command: tuple[str, ...]) -> int:
        """``command`` as a child of this process, awaited without holding a thread: a sign-in
        waits on a person for minutes, and the shared executor's workers deliver Core's answers."""
        child = await asyncio.create_subprocess_exec(*command)
        return await child.wait()

    async def apply_thread_model_choice(self, pick: ThreadModelPick) -> ModelChanged:
        request = pick.request(self.thread_identity.thread_name())
        result = await self.app.preparation.run_thread(
            lambda: self.app.coordination_access.open_current().core.call(request))
        self.run_worker(
            partial(
                DB().record_model_usage,
                self.model_history_scope,
                pick.value,
                last_used=time_ns(),
            ),
            group="model-history",
        )
        if result.forked_from is not None:
            self.flash_success(f"Forked {result.forked_from} → {result.thread} ({result.model})")
        else:
            self.flash_success(f"Model {result.model}")
        return result


class ThreadModelChoiceView:
    """Shared ancestor for the thread-model picker dialog on both Qt and Textual.

    Owns the `(model_state, history_scope)` binding that opens a thread's model + options
    picker; each frontend wraps it in its native modal dialog / screen."""

    def bind_thread_model_choice(
        self, model_state: ThreadModelState, history_scope: str
    ) -> None:
        self.model_state = model_state
        self.history_scope = history_scope
