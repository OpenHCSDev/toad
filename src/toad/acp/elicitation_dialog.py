"""ACP elicitation schema bridge for `toad.client.interactive_dialog`.

Discovered lazily via `ElicitationBridge` so client cold start never imports `acp.schema`
until an ACP elicitation or `FormQuestion` actually arrives.
"""

from __future__ import annotations

from typing import ClassVar

from acp import schema
from metaclass_registry.mro_dispatch import MroDispatch, handles

from toad.client.interactive_dialog import (
    ConfirmDialogField,
    DialogAccepted,
    DialogCancelled,
    DialogDeclined,
    DialogField,
    DialogOption,
    DialogOutcome,
    DialogSpec,
    ElicitationBridge,
    MultiSelectDialogField,
    NumberDialogField,
    SingleSelectDialogField,
    TextDialogField,
)


class MultiSelectItemsDecoder(MroDispatch):
    """Decode ACP multi-select items into `DialogOption` tuples by schema class."""

    @handles(schema.TitledMultiSelectItems)
    def titled(self, items: schema.TitledMultiSelectItems) -> tuple[DialogOption, ...]:
        return tuple(DialogOption.from_raw(option) for option in items.any_of)

    @handles(schema.StringMultiSelectItems)
    def untitled(self, items: schema.StringMultiSelectItems) -> tuple[DialogOption, ...]:
        return tuple(DialogOption(label=value, value=value) for value in items.enum)

    @handles(schema.OtherMultiSelectItems)
    def other(self, items: schema.OtherMultiSelectItems) -> tuple[DialogOption, ...]:
        return ()


class ElicitationFieldDecoder(MroDispatch):
    """Decode ACP `ElicitationSchema` property schemas into `DialogField` members."""

    items_decoder: ClassVar[MultiSelectItemsDecoder] = MultiSelectItemsDecoder()

    @handles(schema.ElicitationStringPropertySchema)
    def string_field(
        self, prop: schema.ElicitationStringPropertySchema, name: str, required: bool,
    ) -> DialogField:
        title = prop.title or name
        description = prop.description or ""
        if prop.one_of:
            options = tuple(DialogOption.from_raw(option) for option in prop.one_of)
            return SingleSelectDialogField(
                name=name, title=title, description=description, required=required,
                options=options, default=prop.default,
            )
        if prop.enum:
            options = tuple(DialogOption(label=value, value=value) for value in prop.enum)
            return SingleSelectDialogField(
                name=name, title=title, description=description, required=required,
                options=options, default=prop.default,
            )
        return TextDialogField(
            name=name, title=title, description=description, required=required,
            default=prop.default or "",
            min_length=prop.min_length, max_length=prop.max_length, pattern=prop.pattern,
        )

    @handles(schema.ElicitationMultiSelectPropertySchema)
    def multiselect_field(
        self, prop: schema.ElicitationMultiSelectPropertySchema, name: str, required: bool,
    ) -> DialogField:
        options = next(self.items_decoder.handlers_for(prop.items))(prop.items)
        return MultiSelectDialogField(
            name=name,
            title=prop.title or name,
            description=prop.description or "",
            required=required,
            options=options,
            default=tuple(prop.default or ()),
            min_items=prop.min_items,
            max_items=prop.max_items,
        )

    @handles(schema.ElicitationBooleanPropertySchema)
    def boolean_field(
        self, prop: schema.ElicitationBooleanPropertySchema, name: str, required: bool,
    ) -> DialogField:
        return ConfirmDialogField(
            name=name,
            title=prop.title or name,
            description=prop.description or "",
            required=required,
            default=bool(prop.default) if prop.default is not None else False,
        )

    @handles(schema.ElicitationIntegerPropertySchema)
    def integer_field(
        self, prop: schema.ElicitationIntegerPropertySchema, name: str, required: bool,
    ) -> DialogField:
        return NumberDialogField(
            name=name,
            title=prop.title or name,
            description=prop.description or "",
            required=required,
            default=prop.default,
            integer=True,
            minimum=float(prop.minimum) if prop.minimum is not None else None,
            maximum=float(prop.maximum) if prop.maximum is not None else None,
        )

    @handles(schema.ElicitationNumberPropertySchema)
    def number_field(
        self, prop: schema.ElicitationNumberPropertySchema, name: str, required: bool,
    ) -> DialogField:
        return NumberDialogField(
            name=name,
            title=prop.title or name,
            description=prop.description or "",
            required=required,
            default=prop.default,
            integer=False,
            minimum=prop.minimum,
            maximum=prop.maximum,
        )

    @handles(schema.ElicitationOtherPropertySchema)
    def other_field(
        self, prop: schema.ElicitationOtherPropertySchema, name: str, required: bool,
    ) -> DialogField:
        return TextDialogField(name=name, title=name, required=required)


class ElicitationOutcomeEncoder(MroDispatch):
    """Encode `DialogOutcome` members into ACP elicitation responses."""

    @handles(DialogAccepted)
    def accepted(self, outcome: DialogAccepted) -> schema.AcceptElicitationResponse:
        content = {key: value for key, value in outcome.values.items() if value is not None}
        return schema.AcceptElicitationResponse(action="accept", content=content)

    @handles(DialogDeclined)
    def declined(self, outcome: DialogDeclined) -> schema.DeclineElicitationResponse:
        return schema.DeclineElicitationResponse(action="decline")

    @handles(DialogCancelled)
    def cancelled(self, outcome: DialogCancelled) -> schema.CancelElicitationResponse:
        return schema.CancelElicitationResponse(action="cancel")


_ELICITATION_DECODER = ElicitationFieldDecoder()
_OUTCOME_ENCODER = ElicitationOutcomeEncoder()


class AcpElicitationBridge(ElicitationBridge):
    """ACP SDK implementation of `ElicitationBridge`."""

    @classmethod
    def option_from_raw(cls, raw: object) -> DialogOption | None:
        if isinstance(raw, schema.EnumOption):
            return DialogOption(
                label=raw.title,
                value=raw.const,
                description=raw.description or "",
            )
        return None

    @classmethod
    def spec_from_elicitation(cls, message: str, requested_schema: object) -> DialogSpec:
        validated = (
            requested_schema
            if isinstance(requested_schema, schema.ElicitationSchema)
            else schema.ElicitationSchema.model_validate(requested_schema)
        )
        required = set(validated.required or ())
        fields = tuple(
            next(_ELICITATION_DECODER.handlers_for(prop))(prop, name, name in required)
            for name, prop in validated.properties.items()
        )
        title = validated.title or message or "Input requested"
        detail = validated.description or (message if validated.title else "")
        return DialogSpec(title=title, message=detail, fields=fields)

    @classmethod
    def is_elicitation_schema(cls, source: object) -> bool:
        return isinstance(source, schema.ElicitationSchema)

    @classmethod
    def encode_outcome(cls, outcome: DialogOutcome) -> schema.CreateElicitationResponse:
        return next(_OUTCOME_ENCODER.handlers_for(outcome))(outcome)
