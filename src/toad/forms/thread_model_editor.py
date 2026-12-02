"""ThreadModel editing: imports agent_comms.registry, so it lives outside the
lightweight forms import path that test_forms guards."""

from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.registry.thread_model import ThreadModel

from toad.form_family import LineFieldEditing
from toad.forms.editors import LineEditor


class ThreadModelFieldEditing(LineFieldEditing):
    """A ThreadModel edited as its declared wire spelling (blank means undeclared)."""

    def value_text(self, value: object) -> str:
        encoded = FieldCodec.encode(value, ThreadModel)
        return "" if encoded is None else str(encoded)

    def read(self, text: str) -> object:
        stripped = text.strip()
        return FieldCodec.decode(ThreadModel, stripped or None)


class ThreadModelEditor(ThreadModelFieldEditing, LineEditor, shows=(ThreadModel,)):
    """A ThreadModel edited by its declared wire spelling."""
    accepts = "text"
