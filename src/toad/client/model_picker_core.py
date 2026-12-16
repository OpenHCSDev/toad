from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from toad.client.command_draft import PreparedChoices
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
    def identity_detail(self) -> str:
        return f" · {self.choice.value}" if self.choice.value not in self.choice.name else ""

    @property
    def plain_label(self) -> str:
        prefix = "✓ " if self.is_current else "  "
        recent = " · recent" if self.is_recent else ""
        fork_tag = " · ↪ forks" if self.will_fork else ""
        return f"{prefix}{self.choice.name}{recent}{self.identity_detail}{fork_tag}"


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


class ModelChoiceNames:
    """The default names shown by model-choice lists."""

    @property
    def choice_name(self) -> str:
        return "models"


class ModelSelectionCore(ModelChoiceNames):
    """Search, recents ranking and provider-connection contract for model pickers."""

    history_scope: str = ""

    @property
    def search_placeholder(self) -> str:
        return f"Search {self.choice_name} or providers…"

    @property
    def can_connect_provider(self) -> bool:
        return True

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
    def start_recents(self, generation: int, scope: str) -> None:
        """Schedule asynchronous loading of recent model IDs for this open generation."""

    def begin_selection_open(self) -> None:
        """Reset search state, rank choices immediately, and load recents asynchronously."""
        self._open_generation += 1
        self.refilter = ResetsHighlight()
        self.recent_ids = []
        self.restart_search()
        self.filter_models(self.refilter)
        self.start_recents(self._open_generation, self.history_scope)

    async def load_recent_choices(self, generation: int, scope: str) -> None:
        recent = await self.recent_choices(scope)
        self.apply_recents(generation, scope, recent)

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

    @property
    def command_draft(self):
        return self.field.metadata(PreparedChoices).owner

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

    async def connect_catalog_provider(self) -> None:
        await self.editor.command_draft.connect_provider()
        if self.selection_active:
            self.filter_models(KeepsHighlight())

    @property
    def choices(self) -> tuple[ModelChoice, ...]:
        return self.editor.catalog_choices()

    @property
    def current(self) -> str:
        return self.editor.catalog_current()

