"""Toolkit-neutral searchable, recent-first model picker core shared by Textual and Qt.

`ModelSelectionCore` owns fuzzy subsequence scoring, recent-first / current-first ranking,
highlight placement across refilters, status-line formatting, and recent-choice generation
fencing. `ThreadModelSelection` is the picker a thread tab opens in both frontends: Core's
one model catalog for the thread, its configuration marking the current pick, and Core's
fork rule badging a pick that would fork. `CatalogModelField` and `CatalogChoiceSelection`
own the binding between a `ModelConfigOption` form field (`PreparedChoices`) and the picker.
Textual's `ModelSelection` / `CatalogField` and Qt's `QtModelSelection` / `QtCatalogField`
inherit these bases and supply only native widgets.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from functools import partial
from time import time_ns
from typing import Protocol

from agent_comms.acp_extension import CoordinationChangedUpdate
from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.registry.threads import ModelChoice as CoreModelChoice
from agent_comms.transport.tools.commands import CommsModelTool, ModelChanged, NamedSubject
from agent_comms.transport.tools.sidebar import CommsModelCatalogTool, CommsThreadConfigurationTool

from toad.acp.agent_configuration import ModelConfigurationSetting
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
        detail = f" · {self.choice.value}" if self.choice.value != self.choice.name else ""
        fork_tag = " · ↪ forks" if self.will_fork else ""
        return f"{prefix}{self.choice.name}{recent}{detail}{fork_tag}"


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
    def highlighted_model_id(self) -> str | None: ...

    @abstractmethod
    def present_filtered_models(
        self,
        ranked: list[RankedModel],
        highlighted_index: int | None,
        summary: str,
    ) -> None: ...

    def filter_models(self, placement: HighlightPlacement) -> None:
        previous_id = self.highlighted_model_id()
        ranked, summary = self.rank_models(self.search_query())
        highlighted = (
            placement.index([entry.choice.value for entry in ranked], previous_id)
            if ranked
            else None
        )
        self.present_filtered_models(ranked, highlighted, summary)

    def search_changed(self) -> None:
        self.filter_models(ResetsHighlight())
        self.refilter = KeepsHighlight()

    def note_highlight_moved(self) -> None:
        self.refilter = KeepsHighlight()

    def submit(self) -> None:
        if (model_id := self.highlighted_model_id()) is not None:
            self.select_model(model_id)

    async def recent_choices(self, scope: str) -> list[str]:
        return await ModelConfigurationSetting().recent_choices(scope)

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
            scored.append((-sum(scores), rank, model.name.casefold(), model.value, model))
        scored.sort(key=lambda item: item[:4])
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
            summary = f"No matching {self.choice_name}"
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
    def model_setting(self) -> ModelConfigurationSetting:
        """The session's current advertised model configuration setting."""

    @property
    def choices(self) -> tuple[ModelChoice, ...]:
        return self.model_setting().choices

    @property
    def current(self) -> str:
        return self.model_setting().current


@dataclass(frozen=True)
class ThreadModelState:
    """Core's model catalog and configuration for one thread: what its picker lists, which
    pick it marks current, and which picks it badges as forking."""

    choices: tuple[ModelChoice, ...]
    configuration: CoordinationChangedUpdate

    @classmethod
    def read(cls, core, thread: str) -> ThreadModelState:
        """Both reads Core answers for any thread, native or CLI inbox (blocking: call it off
        the frontend's loop)."""
        catalog = core.call(CommsModelCatalogTool(thread=thread))
        return cls(
            tuple(choice for choice in catalog.choices if choice.value is not None),
            core.call(CommsThreadConfigurationTool(thread=thread)),
        )

    @property
    def current(self) -> str:
        return self.configuration.model

    def forks(self, model_id: str) -> bool:
        """Core's one fork rule, asked of the thread's declared model."""
        return FieldCodec.decode(CoreModelChoice, model_id).crosses_provider_from(
            self.configuration.declared_model)


class ThreadModelSelection(ModelSelectionCore):
    """The model picker a thread tab opens, in every frontend, over a `ThreadModelState`."""

    model_state: ThreadModelState

    @property
    def choices(self) -> tuple[ModelChoice, ...]:
        return self.model_state.choices

    @property
    def current(self) -> str:
        return self.model_state.current

    def forks(self, model_id: str) -> bool:
        return self.model_state.forks(model_id)


class ThreadModelPicking(ThreadConversationCommands):
    """A thread tab's model pick, the same in every frontend and for every thread, native or
    CLI inbox: the picker opens on Core's state for the thread, and a pick goes through
    Core's comms_model, which forks a pick that crosses providers."""

    model_history_scope: str

    def focus_model_choice(self) -> None:
        """`/model` and a click on the footer's model."""
        self.thread_identity.navigation_target(
            lambda thread: self.run_worker(partial(self.read_model_state, thread), group="model"),
            lambda: self.flash_error("This tab has no thread to choose a model for"))

    async def read_model_state(self, thread: str) -> None:
        state = await self.app.preparation.run_thread(
            lambda: ThreadModelState.read(self.app.coordination_access.open_current().core, thread))
        self.open_model_picker(state)

    @abstractmethod
    def open_model_picker(self, state: ThreadModelState) -> None:
        """Show this frontend's picker over ``state``; a pick calls `apply_thread_model_choice`."""

    async def apply_thread_model_choice(self, model_id: str) -> ModelChanged:
        thread = self.thread_identity.thread_name()
        choice = FieldCodec.decode(CoreModelChoice, model_id)
        result = await self.app.preparation.run_thread(
            lambda: self.app.coordination_access.open_current().core.call(
                CommsModelTool(thread=NamedSubject(thread), model=choice)))
        self.run_worker(partial(
            DB().record_model_usage, self.model_history_scope, model_id, last_used=time_ns()))
        if result.forked_from is not None:
            self.flash_success(f"Forked {result.forked_from} → {result.thread} ({result.model})")
        else:
            self.flash_success(f"Model {result.model}")
        return result
