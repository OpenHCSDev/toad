from textual._context import active_app
from textual_diff_view import DiffView as NativeDiffView

from toad.block_navigation import ConversationBlock


class DiffView(ConversationBlock, NativeDiffView):
    """A native diff shown as one atomic conversation block."""


def make_diff(
    path_original: str,
    path_modified: str,
    code_before: str | None,
    code_after: str | None,
    id: str | None = None,
    classes: str | None = None,
) -> DiffView:
    """Make a diff view widget, configured with the running Toad app's settings."""
    settings = active_app.get().settings.diff
    return DiffView(
        path_original,
        path_modified,
        code_before or "",
        code_after or "",
        classes=classes,
        id=id,
        split=settings.view.split,
        annotations=settings.annotations,
        auto_split=settings.view.auto_split,
        wrap=settings.wrap.enabled,
    )
