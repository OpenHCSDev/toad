"""Toad modal screens declare their hints key before native binding collection."""
from textual import containers
from textual.css.native import Keyword, NativeDeclaration, Percent, Variable
from textual.css.styles import Styles
from textual.screen import ModalScreen as NativeModalScreen
from ui_theme.scheme import BackgroundColour, PrimaryColour

from toad.client.hints import HintHostSurface

from toad.core_event_carrier import CoreEventReceiver
from toad.native_style import CenteredChildren, RightPaddedAuto, SurfaceVertical
from textual.document._editing import EditingMode
from formbridge.hint_keys import HintLabelStyle
from toad.key_mode_editing import KeyModeEditing
from toad.widget_actions import NativeMethodKeys
from toad.widget_actions import DeclaredKeyScopes, DismissibleControl, OpenContextHintsAction, OpenHintsAction

DeclaredKeyScopes.register_modal_scope(NativeModalScreen)


class HintKeys(
    HintHostSurface,
    NativeMethodKeys,
    actions=(OpenHintsAction, OpenContextHintsAction),
):
    """In a Vim profile, f and ctrl+f show the screen's left- and right-click hints."""

    @property
    def key_mode(self) -> type[EditingMode]:
        """The chosen mode's editing engine, as a focused editor's own mode is."""
        return KeyModeEditing.of(self.app.settings.ui.key_mode)

    @property
    def hint_label_style(self) -> type[HintLabelStyle]:
        return self.app.settings.ui.hint_labels


class ModalScreen[Result](HintKeys, NativeModalScreen[Result]):
    """Modal keyboard scope uses the same native declarations as the workspace."""


class DismissibleScreen[Result](DismissibleControl, ModalScreen[Result]):
    def dismiss_control(self) -> None:
        # Textual schedules removal; awaiting from this screen's handler is illegal.
        self.dismiss()


class CenteredScreen(CenteredChildren):
    """A modal whose content sits in the middle of the screen."""



class ShadedScreen(CenteredScreen):
    """The screen beneath shows through a light shade of the background."""

    native_theme = (
        NativeDeclaration.of(Styles.background, Variable(BackgroundColour.name), Percent(40)),
    )


class CenteredDismissibleScreen[Result](CenteredScreen, DismissibleScreen[Result]):
    """A centered modal screen that dismisses on cancel."""


class DismissibleShadedScreen[Result](ShadedScreen, DismissibleScreen[Result]):
    """A shaded centered modal screen that dismisses on cancel."""


class CoreEventDismissibleScreen[Result](CoreEventReceiver, DismissibleShadedScreen[Result]):
    """A shaded dismissible modal screen that receives Core events."""


class SurfacePanel(SurfaceVertical):
    """The surface a modal draws its content on."""


class ModalPanel(SurfacePanel):
    """A nearly full-screen surface framed in the primary colour."""

    native_theme = (NativeDeclaration.of(Styles.border, Keyword("solid"), Variable(PrimaryColour.name)),)

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.width = "95%"
        self.styles.height = "95%"


class ModalFrame(RightPaddedAuto, containers.VerticalGroup):
    """A dialog's content, framed by a faint thick primary border."""

    native_theme = (
        NativeDeclaration.of(Styles.border, Keyword("thick"), Variable(PrimaryColour.name), Percent(20)),
    )

    def apply_native_layout(self) -> None:
        super().apply_native_layout()
        self.styles.margin = (2, 4, 1, 4)
        self.styles.max_width = 100
