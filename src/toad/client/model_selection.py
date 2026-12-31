"""Toolkit-neutral searchable, recent-first model picker core shared by Textual and Qt.

`ModelSelectionCore` owns fuzzy subsequence scoring, recent-first / current-first ranking,
highlight placement across refilters, status-line formatting, and recent-choice generation
fencing; it hands each frontend its rows (`PickerRow`), which a `RowPresenter` draws.
`ThreadModelSelection` is the picker a thread tab opens in both frontends: Core's one model
catalogue for the thread, grouped by the installed CLI that lists each model, its
configuration marking the current pick, and Core's fork rule badging a pick that would fork.
A model whose pick carries options (its reasoning level, its service tier) asks for each in
the same list before the pick is made (`PickStep`). `CatalogModelField` binds a
`ModelConfigOption` form field (`PreparedChoices`) to the picker.
Textual's `ModelSelection` / `CatalogField` and Qt's `QtModelSelection` / `QtCatalogField`
inherit these bases and supply only native widgets.
"""

from __future__ import annotations

import asyncio
import shlex
from abc import ABC, abstractmethod
from dataclasses import dataclass
from functools import cached_property, partial
from itertools import pairwise
from time import time_ns
from typing import ClassVar

from agent_comms.installer.model_listing import CatalogChoice, CatalogModel, CliModels, ModelOption
from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.registry.threads import ModelChoice as CoreModelChoice
from agent_comms.transport.request import CoreAccess
from agent_comms.transport.tools.settings_tools import CommsSetAgentSettingsTool
from agent_comms.transport.tools.model_tools import (
    CommsModelCatalogTool,
    CommsModelTool,
    ModelChanged,
    NamedSubject,
)
from agent_comms.transport.tools.sidebar import CommsThreadConfigurationTool

from toad.client.commands import ThreadConversationCommands
from agent_comms.execution.provider_account import DEFAULT_PROVIDER_ACCOUNT, ProviderAccount
from toad.client.db import DB
from toad.client.command_draft import PreparedChoices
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
from toad.client.provider_login_presentation import ProviderLoginPresentation


@dataclass(frozen=True)
class ThreadModelState:
    """Backend-grouped model catalogue for `/model`, New Thread, and Fork pickers."""

    instances: tuple[CliModels, ...]
    current: str
    owner: str = ""
    forking: frozenset[str] = frozenset()
    notice: str = ""

    @classmethod
    def read(cls, core: CoreAccess, thread: str, *, refresh: bool = False) -> ThreadModelState:
        """Both reads Core answers for any thread, native or CLI inbox (blocking: call it off
        the frontend's loop). Core answers at once, each CLI as far as it has answered;
        ``refresh`` asks every CLI again."""
        catalog = core.call(CommsModelCatalogTool(thread=thread, refresh=refresh))
        configuration = core.call(CommsThreadConfigurationTool(thread=thread))
        forking = frozenset(
            model.value
            for cli in catalog.instances
            for model in cli.listing.offered()
            if FieldCodec.decode(CoreModelChoice, model.value).crosses_provider_from(
                configuration.declared_model
            )
        )
        return cls(
            instances=catalog.instances,
            current=configuration.model,
            owner=catalog.connection.owner,
            forking=forking,
            notice=catalog.connection.model_pick_notice(),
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

    def forks(self, model_id: str) -> bool:
        return model_id in self.forking


@dataclass(frozen=True)
class ThreadModelPick:
    """A model and the value chosen for each option a pick on it carries."""

    model: CatalogModel
    owner: str = ""
    options: tuple[tuple[ModelOption, str], ...] = ()

    @property
    def value(self) -> str:
        return self.model.value

    def option_values(self, target: type) -> dict[str, object]:
        return {
            plan.name: FieldCodec.decode(plan.annotation, value)
            for option, value in self.options
            for plan in option.plans_in(target)
        }

    def request(self, thread: str) -> CommsModelTool:
        return CommsModelTool(
            thread=NamedSubject(thread),
            owner=self.owner,
            model=FieldCodec.decode(CoreModelChoice, self.model.value),
            **self.option_values(CommsModelTool),
        )


class PickStep(ModelChoiceNames, ABC):
    """What a thread's picker lists now: the catalogue's models, or one option's values."""

    @abstractmethod
    def choices(self, state: ThreadModelState) -> tuple[ModelChoice, ...]: ...

    def current(self, state: ThreadModelState) -> str:
        del state
        return ""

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
        # An empty catalogue already shows the notice in its summary.
        if state.notice and state.choices:
            rows.append(HeadingRow(state.notice))
        return rows

    def select(self, selection: ThreadModelSelection, value: str) -> None:
        model = selection.model_state.model(value)
        PickingOption(ThreadModelPick(model, selection.model_state.owner), model.options).advance(selection)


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
        PickingOption(ThreadModelPick(self.pick.model, self.pick.owner,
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


_MULTI_ACCOUNT_PROVIDERS = frozenset({"antigravity", "pi"})
_ADD_ACCOUNT_VALUE = "__add_account__"


class PickingAccount(PickStep):
    """Choose an account to sign in, sign out, or add a new isolated account for ``cli``."""

    choice_name = "accounts"

    def __init__(self, cli: CliModels) -> None:
        self.cli = cli

    def _accounts(self) -> tuple[ProviderAccount, ...]:
        return self.cli.accounts

    def _next_account_name(self, typed: str) -> ProviderAccount:
        candidate = typed.strip().lower().replace(" ", "-")
        existing = {str(account) for account in self._accounts()}
        if candidate and candidate not in existing:
            try:
                return ProviderAccount(candidate)
            except ValueError:
                pass
        if str(DEFAULT_PROVIDER_ACCOUNT) not in existing:
            return DEFAULT_PROVIDER_ACCOUNT
        index = 2
        while f"account-{index}" in existing:
            index += 1
        return ProviderAccount(f"account-{index}")

    def choices(self, state: ThreadModelState) -> tuple[ModelChoice, ...]:
        del state
        items: list[ModelChoice] = []
        accounts = self._accounts()
        if self.cli.account_setting_path:
            for account in accounts:
                label = self.cli.account_label(account)
                if account == self.cli.active_account:
                    items.append(CatalogChoice(
                        name=f"✓ Active: {label}",
                        value=f"use:{account}",
                        description=f"Currently active {self.cli.name} account",
                    ))
                else:
                    items.append(CatalogChoice(
                        name=f"Use account: {label}",
                        value=f"use:{account}",
                        description=f"Switch {self.cli.name} to {label}",
                    ))
        items.append(CatalogChoice(
            name="+ Add new account…",
            value=_ADD_ACCOUNT_VALUE,
            description=f"Create and sign into a new isolated {self.cli.name} account",
        ))
        for account in accounts:
            label = self.cli.account_label(account)
            items.append(CatalogChoice(
                name=f"Sign in: {label}",
                value=f"login:{account}",
                description=f"Re-authenticate {self.cli.name} account {label}",
            ))
            items.append(CatalogChoice(
                name=f"Sign out: {label}",
                value=f"logout:{account}",
                description=f"Clear credentials for {self.cli.name} account {label}",
            ))
        return tuple(items)

    def rows(self, state: ThreadModelState, ranked: list[RankedModel]) -> list[PickerRow]:
        del state
        return [HeadingRow(f"{self.cli.name} accounts"), *(ModelRow(entry) for entry in ranked)]

    def select(self, selection: ThreadModelSelection, value: str) -> None:
        if value == _ADD_ACCOUNT_VALUE:
            account = self._next_account_name("")
            action = "login"
        else:
            action, _, raw_account = value.partition(":")
            account = ProviderAccount(raw_account)
        if action != "use":
            selection.show_step(PickingModel())
        selection.picking.sign_in_from(selection, self.cli, account=account, action=action)


class PickingSignIn(PickStep):
    """Connect a provider: each installed CLI, routed through Core's unified provider login."""

    choice_name = "programs"

    def choices(self, state: ThreadModelState) -> tuple[ModelChoice, ...]:
        return tuple(CatalogChoice(name=cli.name, value=cli.name, description=shlex.join(cli.login))
                     for cli in state.instances)

    def rows(self, state: ThreadModelState, ranked: list[RankedModel]) -> list[PickerRow]:
        return [HeadingRow("Connect a provider"), *(ModelRow(entry) for entry in ranked)]

    def select(self, selection: ThreadModelSelection, value: str) -> None:
        cli = selection.model_state.instance(value)
        if cli.provider in _MULTI_ACCOUNT_PROVIDERS or len(cli.accounts) > 1:
            selection.show_step(PickingAccount(cli))
            return
        selection.show_step(PickingModel())
        selection.picking.sign_in_from(selection, cli)


class ThreadModelSelection(ModelSelectionCore):
    """The model picker a thread tab opens, in every frontend, over a `ThreadModelState`."""

    model_state: ThreadModelState
    step: PickStep = PickingModel()
    # The thread tab that opened this picker: it reads Core, signs in and applies the pick.
    picking: ThreadModelPicking | CatalogModelField

    @property
    def choice_name(self) -> str:
        return self.step.choice_name

    def catalogue_changed(self, state: ThreadModelState) -> None:
        """Core's catalogue as read again: each CLI that answered since fills in."""
        if state.owner != self.model_state.owner:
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
        if notice := self.model_state.notice:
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


class ThreadModelPicking(ThreadConversationCommands, ProviderLoginPresentation):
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

    def sign_in_from(
        self,
        picker: ThreadModelSelection,
        cli: CliModels,
        *,
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> None:
        self.run_worker(
            partial(self.sign_in, picker, cli, account=account, action=action),
            group="model-sign-in",
        )

    async def sign_in(
        self,
        picker: ThreadModelSelection,
        cli: CliModels,
        *,
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> None:
        """Run ``cli``'s auth or active-account switch through Core, then refresh models."""
        thread = self.thread_identity.thread_name()
        if action == "use":
            if not cli.account_setting_path:
                return
            command = CommsSetAgentSettingsTool(
                scope="",
                values={cli.account_setting_path: str(account)},
            )
            await self.app.preparation.run_thread(
                lambda: self.app.coordination_access.open_current().core.call(command),
            )
            updated = await self.catalogue(thread)
            picker.catalogue_changed(updated)
            picker.show_step(PickingAccount(updated.instance(cli.name)))
            return
        provider = cli.provider or cli.name.lower()
        code = await self.app.coordination_access.connection.connect_provider(
            self, provider=provider, account=account, action=action,
        )
        if code:
            self.flash_error(f"{cli.name} {action} ({account}) ended with status {code}")
        picker.catalogue_changed(await self.catalogue(thread, refresh=True))
        await self.follow_catalogue(thread, picker)

    async def apply_thread_model_choice(self, pick: ThreadModelPick) -> ModelChanged:
        thread = self.thread_identity.thread_name()
        state = await self.catalogue(thread)
        if state.owner != pick.owner:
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
        self.flash_success(result.summary())
        return result


class ThreadModelChoiceView:
    """Shared ancestor for the thread-model picker dialog on both Qt and Textual.

    Owns the `(model_state, history_scope)` binding that opens a thread's model + options
    picker; each frontend wraps it in its native modal dialog / screen."""

    selection: ThreadModelSelection

    def bind_thread_model_choice(
        self, model_state: ThreadModelState, history_scope: str
    ) -> None:
        self.model_state = model_state
        self.history_scope = history_scope


class CatalogModelField:
    """Shared binding between a `ModelConfigOption` form field and the unified model picker."""

    empty_catalog_label: str = "Choose / connect a provider…"
    _dialog: ThreadModelChoiceView | None = None

    def open_catalog(self, dialog: ThreadModelChoiceView) -> None:
        dialog.selection.picking = self
        self._dialog = dialog

    @abstractmethod
    def set_catalog_label(self, label: str) -> None:
        """Render the current choice on the native field."""

    def paint(self) -> None:
        self.set_catalog_label(self.catalog_label())
        # The picker can open before the form's first preparation completes.
        if self._dialog is not None:
            self._dialog.selection.catalogue_changed(self.catalog_model_state())

    @property
    def command_draft(self):
        return self.field.metadata(PreparedChoices).owner

    def catalog_parameter(self):
        return self.field.metadata(PreparedChoices).parameter

    def catalog_current(self) -> str:
        return self.catalog_parameter().choice_value(self.field.value)

    def catalog_label(self) -> str:
        current = self.catalog_current()
        return next(
            (choice.name for choice in self.catalog_parameter().options if choice.value == current),
            self.empty_catalog_label,
        )

    def catalog_model_state(self) -> ThreadModelState:
        groups = self.catalog_parameter().offer.groups
        return ThreadModelState(
            instances=groups, current=self.catalog_current(),
            notice="Loading models…" if not groups and self.command_draft.preparing() else "",
        )

    def apply_catalog_pick(self, pick: ThreadModelPick) -> None:
        self.send(self.catalog_parameter().editor_value(pick.value))
        # A draft holds editor values. Match its actual field plans, not the
        # TargetAction envelope or the fields of a different request.
        draft = self.command_draft
        for prepared in draft.choices.values():
            field = prepared.parameter
            for option, value in pick.options:
                if option.applies_to(field.plan):
                    draft.state.update_parameter(field.name, field.editor_value(value))

    def sign_in_from(
        self,
        picker: ThreadModelSelection,
        cli: CliModels,
        *,
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> None:
        task = asyncio.ensure_future(self._sign_in_catalog(picker, cli, account=account, action=action))
        task.add_done_callback(self._sign_in_done)

    async def _sign_in_catalog(
        self,
        picker: ThreadModelSelection,
        cli: CliModels,
        *,
        account: ProviderAccount = DEFAULT_PROVIDER_ACCOUNT,
        action: str = "login",
    ) -> None:
        provider = cli.provider or cli.name.lower()
        await self.command_draft.connect_provider(
            provider=provider,
            account=account,
            action=action,
            account_setting_path=cli.account_setting_path,
        )
        if picker.selection_active:
            updated = self.catalog_model_state()
            picker.catalogue_changed(updated)
            if action == "use":
                picker.show_step(PickingAccount(updated.instance(cli.name)))

    def _sign_in_done(self, task: asyncio.Task) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            self.command_draft.draft_failed(error)
