import base64
import mimetypes
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from agent_comms.execution.image_input import MAX_IMAGE_BYTES, ImageInput
from agent_comms.nominal.field_codec import FieldCodec

from toad.file_kind import FileKind


@dataclass
class Resource(ABC):
    """A project file a prompt names with @, read once; each kind builds its own ACP content."""

    root: Path
    path: Path
    mime_type: str

    @abstractmethod
    def content(self, uri: str) -> dict[str, object]:
        """This file as one ACP prompt content block."""

    def removed_spans(self, start: int, end: int) -> tuple[tuple[int, int], ...]:
        """The spans of the prompt text to drop once this file, referenced at ``start:end``,
        is attached: none, so the @reference stays in the text."""
        return ()


@dataclass
class TextResource(Resource):
    """A file read as text."""

    text: str

    def content(self, uri: str) -> dict[str, object]:
        return {"type": "resource", "resource": {"uri": uri, "text": self.text, "mimeType": self.mime_type}}


@dataclass
class BinaryResource(Resource):
    """A file sent as its bytes, such as a compressed one."""

    data: bytes

    def content(self, uri: str) -> dict[str, object]:
        blob = base64.b64encode(self.data).decode("utf-8")
        return {"type": "resource", "resource": {"uri": uri, "blob": blob, "mimeType": self.mime_type}}


@dataclass
class ImageResource(BinaryResource):
    """An image, attached as an image input; its @reference stays in the composer and history
    but leaves the ACP text, so it is not mistaken for @peer routing."""

    def removed_spans(self, start: int, end: int) -> tuple[tuple[int, int], ...]:
        return ((start, end),)

    def content(self, uri: str) -> dict[str, object]:
        image = ImageInput(base64.b64encode(self.data).decode("ascii"), self.mime_type)
        return {**FieldCodec.encode_record(image), "uri": uri}


class ResourceError(Exception):
    """An error occurred reading a resource."""


def load_resource(root: Path, path: Path, *, attachment_root: Path | None = None) -> Resource:
    """Load a resource from the project directory.

    Args:
        root: The project root.
        path: Relative path within project.

    Returns:
        A resource.
    """
    root = root.resolve()
    resource_path = (root / path).resolve()

    if not resource_path.is_relative_to(root) and not (
        attachment_root is not None and resource_path.is_relative_to(attachment_root.resolve())
    ):
        raise ResourceError("Resource path is not relative to project root.")

    mime_type, encoding = mimetypes.guess_file_type(resource_path)
    mime_type = FileKind.for_path(resource_path).mime_type or mime_type
    if mime_type is None:
        mime_type = "application/octet-stream"

    try:
        if mime_type.startswith("image/"):
            with resource_path.open("rb") as source:
                data = source.read(MAX_IMAGE_BYTES + 1)
            if len(data) > MAX_IMAGE_BYTES:
                raise ResourceError("Image exceeds the 4 MiB attachment limit.")
            return ImageResource(root, resource_path, mime_type, data)
        if encoding is not None:
            return BinaryResource(root, resource_path, mime_type, resource_path.read_bytes())
        return TextResource(root, resource_path, mime_type, resource_path.read_text(encoding, errors="replace"))
    except FileNotFoundError:
        raise ResourceError(f"File not found {str(path)!r}")
    except Exception as error:
        raise ResourceError(f"Failed to read {str(path)!r}; {error}")
