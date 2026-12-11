"""Window sizing settings shared by the native form presentations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from annotated_types import Ge, Gt, Le
from objectstate.config import get_base_config_type
from objectstate.global_config import get_live_global_config
from python_introspect import FieldLabel


@dataclass(frozen=True)
class WindowSizingSettings:
    """The UI's window sizes, declared once for both native frontends."""

    form_width_columns: Annotated[int, FieldLabel("Form width (text columns)"), Ge(1)] = 68
    """Command forms use this width when room permits, and narrow to fit their parent."""

    form_max_width: Annotated[float, FieldLabel("Form width limit"), Gt(0), Le(1)] = 0.95
    """The widest a command form may be relative to the window it opens over."""

    form_max_height: Annotated[float, FieldLabel("Form height limit"), Gt(0), Le(1)] = 0.9
    """Short command forms fit their content; longer forms scroll inside this limit."""

    form_padding_rows: Annotated[int, FieldLabel("Form top/bottom padding (rows)"), Ge(0)] = 1
    """Space inside a command form above and below its controls."""

    form_padding_columns: Annotated[int, FieldLabel("Form side padding (columns)"), Ge(0)] = 2
    """Space inside a command form to the left and right of its controls."""

    form_button_min_width: Annotated[int, FieldLabel("Minimum button width (columns)"), Ge(1)] = 12
    """Apply and Cancel use at least this width, or more when their labels need it."""

    floating_min_width: Annotated[float, FieldLabel("Large-dialog width minimum"), Ge(0), Le(1)] = 0.5
    """Roomy desktop dialogs keep this much working space. Command forms fit their content instead."""

    floating_min_height: Annotated[float, FieldLabel("Large-dialog height minimum"), Ge(0), Le(1)] = 0.7
    """Roomy desktop dialogs keep this much working space. Command forms fit their content instead."""

    @staticmethod
    def live() -> WindowSizingSettings:
        """The configured UI settings; application startup owns global config initialization."""
        config = get_live_global_config(get_base_config_type())
        if config is None:
            raise RuntimeError("Application startup must initialize global UI settings before sizing a window")
        return config.ui
