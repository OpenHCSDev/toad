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
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from functools import cached_property, partial
from itertools import pairwise
from time import time_ns
from typing import ClassVar

from agent_comms.execution.acp_extension import CoordinationChangedUpdate
from agent_comms.installer.model_listing import CatalogChoice, CatalogModel, CliModels, ModelOption
from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.registry.thread_connection import ThreadConnection
from agent_comms.registry.threads import ModelChoice as CoreModelChoice
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.model_tools import (
    CommsModelCatalogTool,
    CommsModelTool,
    ModelChanged,
    ModelCatalog,
    NamedSubject,
)
from agent_comms.transport.tools.sidebar import CommsThreadConfigurationTool

from toad.client.commands import ThreadConversationCommands
from toad.client.db import DB
from toad.client.model_picker_core import (
    HeadingRow,
    KeepsHighlight,
    ModelChoice,
    ModelChoiceNames,
    ModelRow,
    ModelSelectionCore,
    PickerRow,
    RankedModel,
    ResetsHighlight,
)


@dataclass(frozen=True)
class ThreadModelState(ModelCatalog):
    """Core's model catalogue and configuration for one thread: each installed CLI and the
    models it lists, which pick it marks current, and which picks it badges as forking."""

    configuration: CoordinationChangedUpdate

    @classmethod
    def read(cls, core: CoreAccess, thread: str, *, refresh: bool = False) -> ThreadModelState:
        """Both reads Core answers for any thread, native or CLI inbox (blocking: call it off
        the frontend's loop). Core answers at once, each CLI as far as it has answered;
        ``refresh`` asks every CLI again."""
        catalog = core.call(CommsModelCatalogTool(thread=thread, refresh=refresh))
        return cls(
            catalog.instances,
            catalog.connection,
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
    connection: ThreadConnection
    options: tuple[tuple[ModelOption, str], ...] = ()

    @property
    def value(self) -> str:
        return self.model.value

    def request(self, thread: str) -> CommsModelTool:
        chosen = {plan.name: FieldCodec.decode(plan.annotation, value)
                  for option, value in self.options for plan in option.plans_in(CommsModelTool)}
        return CommsModelTool(thread=NamedSubject(thread), owner=self.connection.owner,
                              model=FieldCodec.decode(CoreModelChoice, self.model.value), **chosen)


class PickStep(ModelChoiceNames, ABC):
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
        if notice := state.connection.model_pick_notice():
            rows.append(HeadingRow(notice))
        return rows

    def select(self, selection: ThreadModelSelection, value: str) -> None:
        model = selection.model_state.model(value)
        PickingOption(ThreadModelPick(model, selection.model_state.connection), model.options).advance(selection)


@dataclass(frozen=True)
class PickingOption(PickStep):
    """One option of the model being picked: its values, the one it starts on marked."""

    pick: ThreadModelPick
    remaining: tuple[ModelOption, ...]
    choice_name = "values"

    @property
    def option(self) -> ModelOption:
        return self.remaining[0]

    def advance(self, selection: ThreadModelSelection) -> None:
        """Ask for the next option, confirm if switching backends will fork, else apply the pick."""
        if not self.remaining:
            if selection.model_state.forks(self.pick.value):
                selection.show_step(ConfirmingFork(self.pick))
            else:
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
        PickingOption(ThreadModelPick(self.pick.model, self.pick.connection,
                                      (*self.pick.options, (self.option, value))),
                      self.remaining[1:]).advance(selection)


@dataclass(frozen=True)
class ConfirmingFork(PickStep):
    """OK / Cancel confirmation before a cross-backend model switch forks the thread."""

    pick: ThreadModelPick
    choice_name = "actions"

    def choices(self, state: ThreadModelState) -> tuple[ModelChoice, ...]:
        del state
        return (
            CatalogChoice(
                name="OK — Fork thread",
                value="ok",
                description=f"Create a forked thread using {self.pick.model.name}",
            ),
            CatalogChoice(
                name="Cancel",
                value="cancel",
                description="Return to model list without forking",
            ),
        )

    def current(self, state: ThreadModelState) -> str:
        del state
        return ""

    def rows(self, state: ThreadModelState, ranked: list[RankedModel]) -> list[PickerRow]:
        del state
        return [
            HeadingRow(f"Fork thread to {self.pick.model.name}?"),
            *(ModelRow(entry) for entry in ranked),
        ]

    def select(self, selection: ThreadModelSelection, value: str) -> None:
        if value == "ok":
            selection.choose_pick(self.pick)
        else:
            selection.show_step(PickingModel())


class PickingSignIn(PickStep):
    """Connect a provider: each installed CLI, by the program that signs in to the provider
    its picks run on. The program runs where Core runs."""

    choice_name = "programs"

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

    @property
    def choice_name(self) -> str:
        return self.step.choice_name

    def catalogue_changed(self, state: ThreadModelState) -> None:
        """Core's catalogue as read again: each CLI that answered since fills in."""
        if state.connection.owner != self.model_state.connection.owner:
            raise asyncio.CancelledError("The model picker's connection was replaced")
        self.model_state = state
        if self.selection_active:
            self.filter_models(KeepsHighlight())

    def show_step(self, step: PickStep) -> None:
        self.step = step
        self.restart_search()
        self.filter_models(ResetsHighlight())

    @property
    def can_connect_provider(self) -> bool:
        return bool(self.model_state.instances)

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
        if notice := self.model_state.connection.model_pick_notice():
            return notice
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
        thread = self.thread_identity.thread_name()
        state = await self.catalogue(thread)
        if state.connection.owner != pick.connection.owner:
            raise asyncio.CancelledError("The model picker's connection was replaced")
        request = pick.request(thread)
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
