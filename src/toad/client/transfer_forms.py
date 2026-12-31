"""Shared Formbridge drafts for the transfer dialogs on Qt and Textual."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, ClassVar, Self, cast

from agent_comms.installer.harness_install import Harness
from agent_comms.messaging.exporting import (
    ChannelScope,
    DmScope,
    EverythingScope,
    FullLimit,
    JsonlFormat,
    MaxBytesLimit,
    TextFormat,
    WireExportFormat,
    WireExportScope,
)
from python_introspect.nominal.field_codec import FieldCodec
from agent_comms.registry.thread_results import ImportDirectory
from agent_comms.registry.thread_text import ExpectedSession
from formbridge.forms.declared_fields import DeclaredField, DeclaredViews
from metaclass_registry.declared_family import DeclaredFamily
from objectstate import DottedFieldPath, ObjectState
from python_introspect import FieldLabel
from python_introspect.choices import LabelledChoices

from toad.client.command_draft import FinishesForm
from toad.client.connection import CapturedSource
from toad.client.transfers import ThreadImportRequest, Transfer, WireExportRequest


class ExportFormatInput(DeclaredFamily, affix="FormatInput"):
    """UI labels and default filenames, not another wire-format identity."""

    label: ClassVar[str]
    suffix: ClassVar[str]

    @classmethod
    def destination(cls, stem: Path) -> Path:
        return stem.with_suffix(cls.suffix)

    @classmethod
    @abstractmethod
    def format(cls) -> WireExportFormat: ...


class JsonlFormatInput(ExportFormatInput):
    label = "JSON Lines (.jsonl)"
    suffix = ".jsonl"

    @classmethod
    def format(cls) -> JsonlFormat:
        return JsonlFormat()


class TextFormatInput(ExportFormatInput):
    label = "Readable text (.txt)"
    suffix = ".txt"

    @classmethod
    def format(cls) -> TextFormat:
        return TextFormat()


class ExportScopeInput(DeclaredFamily, affix="ScopeInput"):
    """The dialog's human input grammar; Core resolves the wire scope."""

    label: ClassVar[str]

    @classmethod
    @abstractmethod
    def parse(cls, target: str) -> WireExportScope: ...


class EverythingScopeInput(ExportScopeInput):
    label = "Everything"

    @classmethod
    def parse(cls, target: str) -> EverythingScope:
        return EverythingScope()


class ChannelScopeInput(ExportScopeInput):
    label = "One channel"

    @classmethod
    def parse(cls, target: str) -> ChannelScope:
        return ChannelScope(target)


class DmScopeInput(ExportScopeInput):
    label = "One DM"

    @classmethod
    def parse(cls, target: str) -> DmScope:
        first, second = (name.strip().removeprefix("@") for name in target.split(","))
        return DmScope((first, second))


class ExportFormats(LabelledChoices):
    def labelled_choices(self) -> tuple[tuple[str, object], ...]:
        return tuple((choice.label, choice) for choice in ExportFormatInput.members_with(ExportFormatInput))


class ExportScopes(LabelledChoices):
    def labelled_choices(self) -> tuple[tuple[str, object], ...]:
        return tuple((choice.label, choice) for choice in ExportScopeInput.members_with(ExportScopeInput))


class ImportHarnesses(LabelledChoices):
    def labelled_choices(self) -> tuple[tuple[str, object], ...]:
        return tuple((harness.title, harness) for harness in Harness.members_with(Harness))


class TransferDraft(ABC):
    """Editable transfer inputs; native forms share their declarations and validation."""

    @property
    @abstractmethod
    def path_text(self) -> str: ...

    @abstractmethod
    def request_at(self, path: Path) -> Transfer: ...

    def request(self) -> Transfer:
        text = self.path_text.strip()
        if not text:
            raise ValueError("Enter a file path.")
        return self.request_at(Path(text).expanduser())


@dataclass
class WireExportDraft(TransferDraft):
    destination: Annotated[str, FieldLabel("Destination path")]
    """Where to write the exported history."""
    format: Annotated[type[ExportFormatInput], FieldLabel("File format"), ExportFormats()] = JsonlFormatInput
    """Write structured JSON Lines or readable text."""
    scope: Annotated[type[ExportScopeInput], FieldLabel("History scope"), ExportScopes()] = EverythingScopeInput
    """Export all history, one channel or one DM."""
    target: Annotated[str, FieldLabel("Channel or DM")] = ""
    """For One channel: #channel. For One DM: first,second. Everything ignores this field."""
    max_bytes: Annotated[int | None, FieldLabel("Maximum bytes")] = 5242880
    """Export size ceiling in bytes. Leave unset for full history."""

    @property
    def path_text(self) -> str:
        return self.destination

    def request_at(self, path: Path) -> WireExportRequest:
        scope = self.scope.parse(self.target.strip())
        limit = FullLimit() if self.max_bytes is None else MaxBytesLimit(self.max_bytes)
        return WireExportRequest(path, self.format.format(), scope, limit)


@dataclass
class ThreadImportDraft(TransferDraft):
    harness: Annotated[type[Harness], FieldLabel("Session format"), ImportHarnesses()] = field(
        default_factory=lambda: next(iter(Harness.members_with(Harness))))
    """The application that saved the session."""
    source: Annotated[str, FieldLabel("Source path")] = ""
    """Saved session JSON, OpenCode database, or rollout JSONL."""
    name: Annotated[str, FieldLabel("New thread name")] = ""
    """The imported thread starts stopped."""
    session: Annotated[str, FieldLabel("Session ID")] = ""
    """Only needed to select a session from an OpenCode database. Leave empty for other session formats."""
    worktree: Annotated[str, FieldLabel("Project directory")] = ""
    """Optional override; leave empty to use the session's directory."""

    @property
    def path_text(self) -> str:
        return self.source

    def request_at(self, path: Path) -> ThreadImportRequest:
        name = self.name.strip()
        if not name:
            raise ValueError("Enter a new thread name.")
        return ThreadImportRequest(
            path, self.harness, name,
            FieldCodec.decode(ExpectedSession, self.session.strip() or None),
            FieldCodec.decode(ImportDirectory, self.worktree.strip() or None),
        )


class TransferForm(FinishesForm, DeclaredViews):
    """A transfer's shared draft, request construction and native presentation hooks."""

    heading: ClassVar[str]
    submit_label: ClassVar[str]
    request_kind: ClassVar[type[Transfer] | None] = None
    selected: CapturedSource
    state: ObjectState

    def __init_subclass__(cls, **kwargs: object) -> None:
        shows = (cls.request_kind,) if cls.request_kind is not None else ()
        super().__init_subclass__(shows=shows, **kwargs)

    @classmethod
    def for_kind(cls, kind: type[Transfer]) -> type[Self]:
        return cls.showing((kind,))

    def begin(self, selected: CapturedSource) -> None:
        self.selected = selected
        self.state = ObjectState(self.initial_draft())
        self.state.on_resolved_changed(self.draft_changed)

    @abstractmethod
    def initial_draft(self) -> TransferDraft: ...

    def draft_changed(self, paths: set[str]) -> None:
        """A draft with dependent defaults updates them here."""

    def close_form(self) -> None:
        self.state.off_resolved_changed(self.draft_changed)

    def compose_request(self) -> Transfer:
        for declared in fields(self.state.object_instance):
            DeclaredField(self.state, DottedFieldPath(declared.name)).validate(
                self.state.get_resolved_value(declared.name))
        return cast(TransferDraft, self.state.to_object()).request()

    @abstractmethod
    def show_error(self, text: str) -> None: ...

    @abstractmethod
    def submit(self, request: Transfer) -> None: ...

    def confirm_request(self) -> None:
        self.finish()
        if self.form.refused:
            self.show_error("Correct the marked fields before continuing.")
            return
        try:
            request = self.compose_request()
        except (TypeError, ValueError) as error:
            self.show_error(str(error))
            return
        self.submit(request)


class WireExportForm(TransferForm):
    heading = "Export message history (not a Pi session)"
    submit_label = "Export"
    request_kind = WireExportRequest
    destination_stem: Path

    def initial_draft(self) -> WireExportDraft:
        self.destination_stem = self.selected.root / "exports" / f"wire-{datetime.now(UTC):%Y%m%d-%H%M%S-%f}"
        return WireExportDraft(str(WireExportDraft.format.destination(self.destination_stem)))

    def draft_changed(self, paths: set[str]) -> None:
        if "format" in paths:
            destination = self.state.get_resolved_value("destination")
            defaults = {str(choice.destination(self.destination_stem))
                        for choice in ExportFormatInput.members_with(ExportFormatInput)}
            if destination in defaults:
                chosen = self.state.get_resolved_value("format")
                self.state.update_parameter("destination", str(chosen.destination(self.destination_stem)))


class ThreadImportForm(TransferForm):
    heading = "Import a saved session"
    submit_label = "Import stopped thread"
    request_kind = ThreadImportRequest

    def initial_draft(self) -> ThreadImportDraft:
        return ThreadImportDraft()
