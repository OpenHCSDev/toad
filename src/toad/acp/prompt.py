import base64
import mimetypes
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path

from acp import schema
from acp.helpers import ContentBlock
from agent_comms.execution.image_input import MAX_IMAGE_BYTES, ImageInput
from agent_comms.execution.image_inputs import prompt_images

from agent_comms.nominal.field_codec import FieldCodec
from toad.clipboard_image import attachment_directory
from toad.file_kind import FileKind
from toad.prompt.extract import extract_paths_from_prompt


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


def build(project_path: Path, prompt: str) -> list[ContentBlock]:
    """Build the prompt structure and extract paths with the @ syntax.

    Args:
        project_path: The project root.
        prompt: The prompt text.

    Returns:
        A list of content blocks.
    """
    prompt_content: list[object] = []

    prompt_content.append({"type": "text", "text": prompt})
    image_spans = []
    for path, start, end in extract_paths_from_prompt(prompt):
        if path.endswith("/"):
            continue
        try:
            resource = load_resource(project_path, Path(path), attachment_root=attachment_directory())
        except ResourceError as error:
            if FileKind.for_path(Path(path)).image:
                raise ValueError(str(error)) from error
            # TODO: How should this be handled?
            continue
        prompt_content.append(resource.content(resource.path.resolve().as_uri()))
        image_spans.extend(resource.removed_spans(start, end))

    # Attachment references remain in the composer/history (including queue
    # restoration), but aren't mistaken for @peer routing in the ACP text.
    for start, end in reversed(image_spans):
        prompt = prompt[:start] + prompt[end:]
    if image_spans:
        prompt_content[0]["text"] = prompt.strip()
    request = schema.PromptRequest.model_validate(
        {"sessionId": "attachments", "prompt": prompt_content}, strict=True
    )
    prompt_images(request)  # Validate the combined image count/size too.
    return request.prompt
