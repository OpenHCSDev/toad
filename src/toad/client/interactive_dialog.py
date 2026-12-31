"""Unified interactive dialog model, boundary parsers, and state machine.

One toolkit-neutral declaration owns structured user prompts — single-choice questions,
multi-select checklists, confirmations, text/number inputs, ACP `elicitation/create`
schemas, and multi-question agent payloads (`ask_question` / `AskUserQuestion`) — so
both Textual's `PromptDialog` and Qt's `QtInteractiveDialog` render and validate the
same family without parallel toolkit copies.
"""

from __future__ import annotations

import json
import re
from abc import abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import ClassVar

from python_introspect.nominal.field_codec import boundary_decoder

from metaclass_registry.declared_family import DeclaredFamily
from toad.answer import Ask


class ElicitationBridge(
    DeclaredFamily,
    affix="ElicitationBridge",
    discovery_package="toad.acp.elicitation_dialog",
):
    """ACP elicitation schema bridge, discovered lazily when an elicitation form arrives."""

    @classmethod
    def active(cls) -> type[ElicitationBridge]:
        bridge, = cls.members_with(cls)
        return bridge

    @classmethod
    @abstractmethod
    def option_from_raw(cls, raw: object) -> DialogOption | None: ...

    @classmethod
    @abstractmethod
    def spec_from_elicitation(cls, message: str, requested_schema: object) -> DialogSpec: ...

    @classmethod
    @abstractmethod
    def is_elicitation_schema(cls, source: object) -> bool: ...

    @classmethod
    @abstractmethod
    def encode_outcome(cls, outcome: DialogOutcome) -> object: ...


@dataclass(frozen=True)
class DialogOption:
    """One selectable choice inside a single-select or multi-select field."""

    label: str
    value: str
    description: str = ""

    @property
    def display_label(self) -> str:
        return f"{self.label} — {self.description}" if self.description else self.label

    @classmethod
    def from_enum(cls, values: Iterable[str]) -> tuple[DialogOption, ...]:
        """Build identical label/value choices from a sequence of enum strings."""
        return tuple(cls(label=value, value=value) for value in values)

    @classmethod
    @boundary_decoder
    def from_raw(cls, raw: object) -> DialogOption:
        if isinstance(raw, cls):
            return raw
        if isinstance(raw, str):
            return cls(label=raw, value=raw)
        if isinstance(raw, Mapping):
            label = str(
                raw.get("label")
                or raw.get("title")
                or raw.get("text")
                or raw.get("value")
                or raw.get("const")
                or ""
            )
            value = str(
                raw.get("value")
                if raw.get("value") is not None
                else raw.get("const")
                if raw.get("const") is not None
                else raw.get("id")
                if raw.get("id") is not None
                else label
            )
            description = str(raw.get("description") or "")
            return cls(label=label, value=value, description=description)
        bridged = ElicitationBridge.active().option_from_raw(raw)
        if bridged is not None:
            return bridged
        text = str(raw)
        return cls(label=text, value=text)


@dataclass(frozen=True, kw_only=True)
class DialogField(DeclaredFamily, affix="DialogField"):
    """One interactive question or input inside a dialog."""

    name: str
    title: str
    description: str = ""
    required: bool = True

    def section_heading(self) -> str:
        """Heading shown above this field's control (empty when the control owns its title)."""
        return self.title

    @property
    def is_quick_choice(self) -> bool:
        """Whether a lone field of this kind commits directly on a single option pick."""
        return False

    def initial_value(self) -> object:
        """Starting value before the user edits this field."""
        return self.default

    @abstractmethod
    def coerce(self, value: object) -> object:
        """Convert the UI's held value into its canonical Python value."""

    @abstractmethod
    def validate(self, value: object) -> str | None:
        """Return a plain-English validation message, or None when the value is valid."""

    def to_elicitation_value(self, value: object) -> str | int | float | bool | list[str] | None:
        coerced = self.coerce(value)
        return coerced  # type: ignore[return-value]


@dataclass(frozen=True, kw_only=True)
class SelectDialogField(DialogField, declared_name=None):
    """Dialog field presenting selectable options with optional free-text entry."""

    options: tuple[DialogOption, ...]
    allow_other: bool = False

    def allowed_values(self) -> set[str]:
        return {option.value for option in self.options}

    def disallows(self, value: str) -> bool:
        allowed = self.allowed_values()
        return not self.allow_other and bool(allowed) and value not in allowed

    def unknown_values(self, values: Sequence[str]) -> list[str]:
        if self.allow_other:
            return []
        allowed = self.allowed_values()
        return [item for item in values if item not in allowed] if allowed else []


@dataclass(frozen=True, kw_only=True)
class SingleSelectDialogField(SelectDialogField):
    """Pick one option from a declared list (optionally allowing custom 'Other' text)."""

    default: str | None = None

    @property
    def is_quick_choice(self) -> bool:
        return not self.allow_other and bool(self.options)

    def coerce(self, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text if text else None

    def validate(self, value: object) -> str | None:
        selected = self.coerce(value)
        if selected is None:
            return "Choose an option." if self.required else None
        if self.disallows(selected):
            return f"{selected!r} is not one of the offered choices."
        return None


@dataclass(frozen=True, kw_only=True)
class MultiSelectDialogField(SelectDialogField):
    """Pick zero or more options from a declared list."""

    default: tuple[str, ...] = ()
    min_items: int | None = None
    max_items: int | None = None

    def coerce(self, value: object) -> list[str]:
        if value is None:
            return []
        if isinstance(value, str):
            text = value.strip()
            return [text] if text else []
        if isinstance(value, (list, tuple, set, frozenset)):
            seen: dict[str, None] = {}
            for item in value:
                text = str(item).strip()
                if text:
                    seen[text] = None
            return list(seen)
        return [str(value)]

    def validate(self, value: object) -> str | None:
        chosen = self.coerce(value)
        minimum = self.min_items if self.min_items is not None else (1 if self.required else 0)
        if len(chosen) < minimum:
            return f"Select at least {minimum} option{'s' if minimum != 1 else ''}."
        if self.max_items is not None and len(chosen) > self.max_items:
            return f"Select at most {self.max_items} option{'s' if self.max_items != 1 else ''}."
        unknown = self.unknown_values(chosen)
        if unknown:
            return f"Unknown selection: {', '.join(unknown)}."
        return None


@dataclass(frozen=True, kw_only=True)
class ConfirmDialogField(DialogField):
    """Yes/no boolean confirmation."""

    default: bool = False

    def section_heading(self) -> str:
        return ""

    def coerce(self, value: object) -> bool:
        return bool(value)

    def validate(self, value: object) -> str | None:
        return None


@dataclass(frozen=True, kw_only=True)
class TextDialogField(DialogField):
    """Free-text input, single-line or multi-line."""

    default: str = ""
    placeholder: str = ""
    multiline: bool = False
    min_length: int | None = None
    max_length: int | None = None
    pattern: str | None = None

    def coerce(self, value: object) -> str:
        return "" if value is None else str(value)

    def validate(self, value: object) -> str | None:
        text = self.coerce(value)
        if self.required and not text.strip():
            return "Enter a value."
        if self.min_length is not None and len(text) < self.min_length:
            return f"Must be at least {self.min_length} characters."
        if self.max_length is not None and len(text) > self.max_length:
            return f"Must be at most {self.max_length} characters."
        if self.pattern and text and re.search(self.pattern, text) is None:
            return f"Must match pattern {self.pattern}."
        return None


@dataclass(frozen=True, kw_only=True)
class NumberDialogField(DialogField):
    """Integer or floating-point numeric input."""

    default: int | float | None = None
    integer: bool = False
    minimum: float | None = None
    maximum: float | None = None

    def initial_value(self) -> str:
        return "" if self.default is None else str(self.default)

    @property
    def placeholder(self) -> str:
        return "Whole number" if self.integer else "Number"

    def coerce(self, value: object) -> int | float | None:
        if value is None:
            return None
        if isinstance(value, bool):
            return None
        if isinstance(value, int):
            return value if self.integer else float(value)
        if isinstance(value, float):
            return int(value) if self.integer and value.is_integer() else value
        text = str(value).strip()
        if not text:
            return None
        return int(text) if self.integer else float(text)

    def validate(self, value: object) -> str | None:
        try:
            parsed = self.coerce(value)
        except ValueError:
            return "Enter a whole number." if self.integer else "Enter a number."
        if parsed is None:
            return "Enter a number." if self.required else None
        if self.minimum is not None and parsed < self.minimum:
            return f"Must be at least {self.minimum}."
        if self.maximum is not None and parsed > self.maximum:
            return f"Must be at most {self.maximum}."
        return None


class DialogOutcome(DeclaredFamily, affix="DialogOutcome"):
    """What the user chose for an interactive dialog."""

    accepted: ClassVar[bool] = False

    def to_elicitation_response(self) -> object:
        """Encode this outcome for ACP `elicitation/create`."""
        return ElicitationBridge.active().encode_outcome(self)

    def requests(self, form):
        """What this outcome sends for a question a thread asks (`AskedForm`): closing the dialog
        answers nothing, and the question stays open."""
        return ()


@dataclass(frozen=True)
class DialogAccepted(DialogOutcome):
    values: dict[str, object]
    accepted: ClassVar[bool] = True

    def requests(self, form):
        return (form.accepted({key: value for key, value in self.values.items() if value is not None}),)


@dataclass(frozen=True)
class DialogDeclined(DialogOutcome):
    def requests(self, form):
        return (form.declined(),)


@dataclass(frozen=True)
class DialogCancelled(DialogOutcome):
    pass


@dataclass(frozen=True)
class DialogSpec:
    """One structured interactive dialog rendered identically by Textual and Qt."""

    title: str
    message: str = ""
    fields: tuple[DialogField, ...] = ()
    submit_label: str = "Submit"
    decline_label: str = "Decline"
    cancel_label: str = "Cancel"

    @property
    def is_quick_choice(self) -> bool:
        return len(self.fields) == 1 and self.fields[0].is_quick_choice

    @classmethod
    def from_elicitation(
        cls,
        message: str,
        requested_schema: object,
    ) -> DialogSpec:
        return ElicitationBridge.active().spec_from_elicitation(message, requested_schema)

    @classmethod
    def from_questions(
        cls,
        questions: Sequence[Mapping[str, object]],
        *,
        title: str = "",
        message: str = "",
    ) -> DialogSpec:
        """Decode the common multi-question / single-or-multi-select prompt pattern
        (`ask_question`, `AskUserQuestion`, CLI prompt cards)."""
        fields: list[DialogField] = []
        for index, raw in enumerate(questions):
            prompt_text = str(raw.get("question") or raw.get("title") or f"Question {index + 1}")
            field_name = str(raw.get("name") or raw.get("id") or raw.get("header") or f"q{index + 1}")
            description = str(raw.get("description") or "")
            raw_options = raw.get("options") or raw.get("choices") or ()
            options = tuple(DialogOption.from_raw(item) for item in raw_options)  # type: ignore[union-attr]
            multi = bool(raw.get("is_multi_select") or raw.get("multiSelect") or raw.get("multi_select"))
            allow_other = bool(raw.get("allow_other", True)) if options else False
            required = bool(raw.get("required", True))
            if options and multi:
                fields.append(MultiSelectDialogField(
                    name=field_name, title=prompt_text, description=description,
                    required=required, options=options, allow_other=allow_other,
                ))
            elif options:
                fields.append(SingleSelectDialogField(
                    name=field_name, title=prompt_text, description=description,
                    required=required, options=options, allow_other=allow_other,
                ))
            elif raw.get("type") == "boolean":
                fields.append(ConfirmDialogField(
                    name=field_name, title=prompt_text, description=description,
                    required=required, default=bool(raw.get("default", False)),
                ))
            else:
                fields.append(TextDialogField(
                    name=field_name, title=prompt_text, description=description,
                    required=required,
                    default=str(raw.get("default") or ""),
                    placeholder=str(raw.get("placeholder") or ""),
                    multiline=bool(raw.get("multiline", False)),
                ))
        heading = title or (fields[0].title if len(fields) == 1 else "Questions")
        return cls(title=heading, message=message, fields=tuple(fields))

    @classmethod
    def from_ask(cls, ask: Ask) -> DialogSpec:
        """Lift an existing single-choice `Ask` into the unified dialog model."""
        options = tuple(DialogOption(label=answer.text, value=answer.id) for answer in ask.options)
        field = SingleSelectDialogField(
            name="answer",
            title=ask.question or "Choose an option",
            options=options,
            default=options[0].value if options else None,
            allow_other=False,
        )
        return cls(title=ask.question or "Choose an option", fields=(field,))

    @classmethod
    @boundary_decoder
    def parse(cls, source: object) -> DialogSpec:
        """Unified boundary decoder for any supported dialog payload."""
        if isinstance(source, cls):
            return source
        if isinstance(source, Ask):
            return cls.from_ask(source)
        if isinstance(source, str):
            return cls.parse(json.loads(source))
        if isinstance(source, Mapping):
            if "requestedSchema" in source or "requested_schema" in source:
                raw_schema = source.get("requestedSchema") or source.get("requested_schema")
                return cls.from_elicitation(str(source.get("message") or ""), raw_schema)
            if "properties" in source and isinstance(source["properties"], Mapping):
                return cls.from_elicitation(str(source.get("message") or ""), source)
            if "questions" in source and isinstance(source["questions"], Sequence):
                return cls.from_questions(
                    source["questions"],
                    title=str(source.get("title") or ""),
                    message=str(source.get("message") or ""),
                )
            if "question" in source or "options" in source:
                return cls.from_questions(
                    [source],
                    title=str(source.get("title") or ""),
                    message=str(source.get("message") or ""),
                )
        if ElicitationBridge.active().is_elicitation_schema(source):
            return cls.from_elicitation(source.title or "", source)
        raise ValueError(f"Unsupported interactive dialog payload: {type(source).__name__}")


class InteractiveDialogOwner:
    """Shared state machine for an inline interactive dialog, inherited by Textual and Qt.

    Plain mixin (no ABCMeta) so Textual's `Widget` metaclass and Qt's `PyQtWidgetMeta`
    both inherit it cleanly without metaclass conflict.
    """

    _dialog_spec: DialogSpec | None = None
    _dialog_callback: Callable[[DialogOutcome], None] | None = None

    def init_dialog_owner(self) -> None:
        self._dialog_spec = None
        self._dialog_callback = None
        self._dialog_values: dict[str, object] = {}
        self._dialog_errors: dict[str, str] = {}
        self._dialog_multi_other: dict[str, str] = {}

    def dismiss_control(self) -> None:
        self.cancel_dialog()

    @property
    def dialog_spec(self) -> DialogSpec | None:
        return self._dialog_spec

    @property
    def dialog_values(self) -> dict[str, object]:
        return self._dialog_values

    @property
    def dialog_errors(self) -> dict[str, str]:
        return self._dialog_errors

    @property
    def dialog_open(self) -> bool:
        return self._dialog_spec is not None

    def open_dialog(
        self,
        spec: DialogSpec,
        callback: Callable[[DialogOutcome], None] | None = None,
    ) -> None:
        self._dialog_spec = spec
        self._dialog_callback = callback
        self._dialog_values = {field.name: field.initial_value() for field in spec.fields}
        self._dialog_errors = {}
        self._dialog_multi_other = {}
        self.present_dialog(spec)

    def withdraw_dialog(self, spec: DialogSpec) -> None:
        if self._dialog_spec is spec:
            self.close_dialog()

    def close_dialog(self) -> None:
        self._dialog_spec = None
        self._dialog_callback = None
        self._dialog_values = {}
        self._dialog_errors = {}
        self._dialog_multi_other = {}
        self.clear_dialog()

    def set_dialog_value(self, name: str, value: object) -> None:
        self._dialog_values[name] = value
        if name in self._dialog_errors:
            self._dialog_errors.pop(name, None)
            self.show_dialog_errors(dict(self._dialog_errors))

    def toggle_dialog_option(self, name: str, option_value: str, selected: bool) -> None:
        current = list(self._dialog_values.get(name) or ())
        if selected and option_value not in current:
            current.append(option_value)
        elif not selected and option_value in current:
            current.remove(option_value)
        self.set_dialog_value(name, current)

    def text_value(self, field: DialogField) -> str:
        return str(self._dialog_values.get(field.name) or "")

    def update_multi_other(self, name: str, text: str) -> None:
        previous = self._dialog_multi_other.get(name, "")
        if previous:
            self.toggle_dialog_option(name, previous, False)
        cleaned = text.strip()
        self._dialog_multi_other[name] = cleaned
        if cleaned:
            self.toggle_dialog_option(name, cleaned, True)

    def pick_quick_option(self, name: str, option_value: str) -> bool:
        self.set_dialog_value(name, option_value)
        return self.commit_dialog()

    def validate_dialog(self) -> dict[str, str]:
        spec = self._dialog_spec
        if spec is None:
            return {}
        errors: dict[str, str] = {}
        for field in spec.fields:
            error = field.validate(self._dialog_values.get(field.name))
            if error is not None:
                errors[field.name] = error
        return errors

    def commit_dialog(self) -> bool:
        spec = self._dialog_spec
        if spec is None:
            return False
        errors = self.validate_dialog()
        if errors:
            self._dialog_errors = errors
            self.show_dialog_errors(dict(errors))
            return False
        resolved = {
            field.name: field.to_elicitation_value(self._dialog_values.get(field.name))
            for field in spec.fields
        }
        self._finish_dialog(DialogAccepted(resolved))
        return True

    def decline_dialog(self) -> None:
        if self._dialog_spec is not None:
            self._finish_dialog(DialogDeclined())

    def cancel_dialog(self) -> None:
        if self._dialog_spec is not None:
            self._finish_dialog(DialogCancelled())

    def _finish_dialog(self, outcome: DialogOutcome) -> None:
        callback = self._dialog_callback
        self.close_dialog()
        if callback is not None:
            callback(outcome)

    @abstractmethod
    def present_dialog(self, spec: DialogSpec) -> None:
        """Render the dialog fields and make the panel visible."""

    @abstractmethod
    def clear_dialog(self) -> None:
        """Remove rendered controls and hide the panel."""

    @abstractmethod
    def show_dialog_errors(self, errors: dict[str, str]) -> None:
        """Display per-field validation messages."""
