"""The action family every client offers: what each action is called, when it is offered,
the keys it declares and what it does through the shared host. A client projects the
declared keys into its own bindings; members whose bodies need one toolkit are declared
in that toolkit's modules, as members of this same family."""

from __future__ import annotations

import inspect
import os
import shlex
import shutil
import subprocess
from abc import ABC, abstractmethod
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal, ClassVar, Generic, Self, TypeVar, cast

from agent_comms.nominal.field_codec import FieldCodec
from agent_comms.planning.command import Command
from formbridge.key_declarations import InputMode, KeyDeclaration, KeyDeclarationType, TextEntryMode
from formbridge.operations import OperationKind

from metaclass_registry.declared_family import (
    DeclaredFamily,
    DeclaredOrder,
    FamilyMeta,
    declared_words,
)
from toad.client.pending import ActionRunning, awaited
from toad.client.platform import host
from toad.client.transfers import Transfer
from toad.core.session_requests import SessionMove, SessionNavigate
from toad.key_modes import ModalKeyMode
from toad.session_navigation import ChannelsReveal


@awaited(ActionRunning)
class MenuActionRun(OperationKind):
    """One application action chosen from the menu."""


Context = TypeVar("Context")


class DuplicateSavedKey(TypeError):
    """Two key declarations would be saved under one name: raised as the second class is
    created, so the clash fails at import in development and CI, never in a user's toad.json."""


class KeyFamilyMeta(FamilyMeta, KeyDeclarationType):
    """A named command family whose classes declare native key overlap.

    Each member is also the owner of the name a saved keymap stores for it: its class name,
    unless a member whose class name another declaration already uses declares `saved_key`
    in its own body. Names are unique by construction — a second member saved under one
    name raises `DuplicateSavedKey` while it is being created — and none names a module,
    so moving a declaration between modules never unbinds a user's keys."""

    _saved: ClassVar[dict[str, type]] = {}
    _saved_by_identity: ClassVar[dict[str, str]] = {}

    def __init__(cls, name: str, bases: tuple[type, ...], namespace: dict[str, object],
                 **options: object) -> None:
        super().__init__(name, bases, namespace, **options)
        if inspect.isabstract(cls) or cls.declared_name is None:
            return  # a family root or abstract layer: never a saved keymap entry
        key = cls.saved_key_name()
        held = KeyFamilyMeta._saved.get(key)
        if held is not None and (held.__module__, held.__qualname__) != (cls.__module__, cls.__qualname__):
            raise DuplicateSavedKey(
                f"{cls.__module__}.{cls.__qualname__} would be saved in keymaps as {key!r}, "
                f"which already names {held.__module__}.{held.__qualname__}; declare "
                f"`saved_key` in its class body")
        foreign = next((declared for declared in KeyDeclaration._declared
                        if declared.__qualname__ == key and not isinstance(declared, KeyFamilyMeta)
                        and not inspect.isabstract(declared)), None)
        if foreign is not None:
            raise DuplicateSavedKey(
                f"{cls.__module__}.{cls.__qualname__} would be saved in keymaps as {key!r}, "
                f"the name of {foreign.__module__}.{foreign.__qualname__}; declare `saved_key`")
        KeyFamilyMeta._saved[key] = cls
        KeyFamilyMeta._saved_by_identity[KeyDeclaration.qualified(cls)] = key

    def saved_key_name(cls) -> str:
        """The name this member is saved under: declared in its own body, else its class."""
        return cast(str, cls.saved_key) if "saved_key" in cls.__dict__ else cls.__qualname__

    @staticmethod
    def saved_name_of(identity: str) -> str | None:
        """The saved name of the toad declaration with this identity; None for a command toad
        does not declare (a Textual binding, a formbridge key), which is saved by identity."""
        return KeyFamilyMeta._saved_by_identity.get(identity)

    @staticmethod
    def saved_members() -> tuple[type, ...]:
        return tuple(KeyFamilyMeta._saved.values())


class DeclaredAction(KeyDeclaration[Context], Command, DeclaredFamily, Generic[Context],
                     metaclass=KeyFamilyMeta, affix="Action"):
    """Only a client's boundary decodes an external action name. A member declares its
    keys, and its title and docstring are the only text any view shows for it."""

    keys: ClassVar[Mapping[type[InputMode], tuple[str, ...]]] = MappingProxyType({})
    show: ClassVar[bool] = False
    priority: ClassVar[bool] = False
    key_display: ClassVar[str | None] = None
    binding_prefix: ClassVar[str] = ""

    @classmethod
    def default_title(cls) -> str:
        """The class's own derived name, never its declared_name: views show what a member does."""
        return declared_words(cls.__name__.removesuffix(cls._family_affix)).replace("_", " ").capitalize()

    @classmethod
    def declarations(cls) -> Iterator[type[Self]]:
        """The native registry filters by this class, so each member is one of its own."""
        return cast("Iterator[type[Self]]", super().declarations())

    @classmethod
    def summary(cls) -> str:
        """The nearest docstring a member declares; the family roots document code, not keys."""
        root = cls.family_root
        return next((inspect.cleandoc(base.__doc__) for base in cls.__mro__
                     if issubclass(base, root) and base is not root and base.__doc__), "")

    @classmethod
    def binding_name(cls) -> str:
        return cls.binding_prefix + cls.declared_name

    @classmethod
    def command_for_key(cls, mode: type[InputMode], key: str) -> Self:
        return cls()

    @classmethod
    def refine_binding[Binding](cls, binding: Binding) -> Binding:
        """A family whose bindings carry more of its declaration completes them here."""
        return binding

    @classmethod
    def exclusive_claims[Binding](cls, bindings: tuple[Binding, ...]) -> tuple[Binding, ...]:
        """The keys this member claims against every other scope's: none unless it says so."""
        return ()

    def __call__(self, context: Context) -> object:
        return self.apply(context)

    @classmethod
    def parse(cls, parameters: tuple[object, ...]):
        if parameters:
            raise ValueError(f"{cls.declared_name} takes no parameters")
        return cls()

    @classmethod
    def require_unwritten(cls, name: str, writers: tuple[type, ...]) -> None:
        """A generated dispatcher may not replace an action a class wrote: a member whose apply
        calls that action would then call itself."""
        if writers:
            raise TypeError(f"{cls.__qualname__} would replace {writers[0].__qualname__}.{name}")

    @classmethod
    def offered(cls, context: Context) -> Iterator[Self]:
        """What the menu and the palette offer for this member: itself, where it is available."""
        command = cls()
        if command.available(context):
            yield command

    def label(self, context: Context) -> str:
        """A state-dependent title overrides this; every other member shows its title."""
        return self.title

    # The capability a context must have for this action to run on it. A frontend binds a
    # family's keys only for the members its context has the capability for (`runs_on`), so a
    # member that reaches another toolkit's chrome is never bound there, and running a bound
    # one never has to guess whether its context fits.
    context_capability: ClassVar[type] = object

    @classmethod
    def runs_on(cls, context: object) -> bool:
        return isinstance(context, cls.context_capability)

    def available(self, context: Context) -> bool | None:
        return True

    def engine_boundary(self, editor: object) -> bool:
        """An external engine offers this action at its key; only an EngineKey member is asked."""
        return False

    def key_available(self, context: Context) -> bool | None:
        """Keyboard scope may be narrower than menu/palette command availability."""
        return self.available(context)

    @abstractmethod
    def apply(self, context: Context) -> object: ...


class System:
    """Only its key reaches the action: no menu, palette or key panel shows it."""

    system: ClassVar[bool] = True

    @classmethod
    def offered(cls, context: object) -> Iterator[Self]:
        return iter(())


class ReplacesFrameworkAction:
    """A member declared to stand in for one of the toolkit's own actions (Screen.action_dismiss,
    App.action_quit): replacing that written action is its purpose.

    A mixin listed before the member's family base (a declaration belongs to one family, so it
    cannot subclass DeclaredAction itself). Listed after it, DeclaredAction's own check runs,
    sees the toolkit writer and refuses at class creation: wrong order fails loudly."""

    @classmethod
    def require_unwritten(cls, name: str, writers: tuple[type, ...]) -> None:
        """Only the toolkit's own writers are exempt. An action a toad class wrote is refused here
        as for every declaration: this member's apply would call itself."""
        super().require_unwritten(name, tuple(
            writer for writer in writers if not writer.__module__.startswith("textual.")))


class MenuPlace(DeclaredOrder):
    """Where a member sits in the menu and the palette; within a place, declaration order."""


class InMenu(MenuPlace):
    """The menu's body."""




class InApplicationMenu:
    """An application action shown in the hamburger menu and footer."""

    show: ClassVar[bool] = True

    def menu_entries(self, app) -> tuple[tuple[ApplicationAction, str], ...]:
        return ((self, self.label(app)),)


class OmittedFromPalette:
    """An application action not offered in the command palette."""

    def palette_entries(self, app) -> tuple[tuple[ApplicationAction, str], ...]:
        del app
        return ()


class MenuBranch(InApplicationMenu):
    """Mixin declaring which nested submenu an ``ApplicationAction`` belongs to.

    Actions inheriting a ``MenuBranch`` subclass are automatically discovered and
    grouped under that submenu by ``ApplicationAction.menu_tree`` — never manually
    listed at the top level of the hamburger menu."""

    branch_title: ClassVar[str] = ""

    @classmethod
    def menu_branch(cls) -> type[MenuBranch] | None:
        return next(
            (base for base in cls.__mro__
             if base is not MenuBranch and issubclass(base, MenuBranch)
             and "branch_title" in base.__dict__ and base.branch_title),
            None,
        )


class NavigateMenu(MenuBranch):
    branch_title = "Navigate"


class ViewMenu(MenuBranch):
    branch_title = "View"


class OpensWindow:
    """Actions that open a window over the app, including each offered transfer."""

    @classmethod
    def window_commands(cls, app) -> Iterator[tuple[ApplicationAction, str]]:
        for command, label in ApplicationAction.menu(app):
            if isinstance(command, cls):
                yield command, label


class BusMenu(OpensWindow, MenuBranch):
    branch_title = "Bus"




class OpenInMenu(MenuBranch):
    branch_title = "Open in"

    def palette_label(self, app) -> str:
        return f"{self.branch_title}: {super().palette_label(app)}"


class ApplicationMenuNode(ABC):
    """One node in ``ApplicationAction.menu_tree``: either a leaf action or a submenu branch."""

    @abstractmethod
    def to_menu_entry(self, make_leaf) -> object:
        """Convert this node into a frontend `MenuEntry` via ``make_leaf(command, label)``."""

    @abstractmethod
    def textual_option(self) -> tuple[ApplicationMenuNode, str]:
        """Pair of `(choice, display_label)` for Textual's `ContextMenu`."""

    @abstractmethod
    async def activate_in_textual(self, button, invoke_command) -> None:
        """Execute a leaf action or open this branch's submenu in Textual."""


@dataclass(frozen=True)
class ApplicationMenuItem(ApplicationMenuNode):
    """One leaf command in ``ApplicationAction.menu_tree``."""

    command: ApplicationAction
    label: str

    def to_menu_entry(self, make_leaf) -> object:
        return make_leaf(self.command, self.label)

    def textual_option(self) -> tuple[ApplicationMenuNode, str]:
        return (self, self.label)

    async def activate_in_textual(self, button, invoke_command) -> None:
        await invoke_command(self.command.apply, button.app)


@dataclass(frozen=True)
class ApplicationMenuBranch(ApplicationMenuNode):
    """One auto-discovered nested submenu in ``ApplicationAction.menu_tree``."""

    title: str
    items: tuple[ApplicationMenuItem, ...]

    def to_menu_entry(self, make_leaf) -> object:
        children = tuple(item.to_menu_entry(make_leaf) for item in self.items)
        return make_leaf.branch(self.title, children)

    def textual_option(self) -> tuple[ApplicationMenuNode, str]:
        return (self, f"{self.title} ▸")

    async def activate_in_textual(self, button, invoke_command) -> None:
        del invoke_command
        button.open_branch(self)


class ApplicationAction(DeclaredAction, InMenu, affix="Action"):
    """Declared application shortcuts resolve before an editor takes the key."""

    binding_prefix = "app."
    priority = True

    async def apply_and_wait(self, app) -> None:
        """Finish the chosen action before the caller inspects its result."""
        result = self.apply(app)
        if inspect.isawaitable(result):
            await result

    def description(self) -> str:
        return type(self).summary()

    def palette_label(self, app) -> str:
        """Label shown in the flat command palette; submenus may qualify it."""
        return self.label(app)

    def palette_entries(self, app) -> tuple[tuple[ApplicationAction, str], ...]:
        return ((self, self.palette_label(app)),)

    def menu_entries(self, app) -> tuple[tuple[ApplicationAction, str], ...]:
        del app
        return ()

    @classmethod
    def exclusive_claims[Binding](cls, bindings: tuple[Binding, ...]) -> tuple[Binding, ...]:
        return bindings

    @classmethod
    def _ordered_offered(cls, app) -> tuple[ApplicationAction, ...]:
        return tuple(
            command
            for member in sorted(cls.members_with(cls), key=MenuPlace.position_of)
            for command in member.offered(app)
        )

    @classmethod
    def palette(cls, app) -> tuple[tuple[ApplicationAction, str], ...]:
        """Every offered palette member under its palette label, by menu place then in
        declaration order: what the command palette searches. A `System` member offers nothing."""
        return tuple(
            entry
            for command in cls._ordered_offered(app)
            for entry in command.palette_entries(app)
        )

    @classmethod
    def menu(cls, app) -> tuple[tuple[ApplicationAction, str], ...]:
        """The offered `InApplicationMenu` members under their menu label. Other members
        are keybinding/command-palette only; they never appear in the burger menu, so Qt and
        Textual show exactly the same list (whichever members they've imported), and debug
        poke-actions never leak into the user menu."""
        return tuple(
            entry
            for command in cls._ordered_offered(app)
            for entry in command.menu_entries(app)
        )

    @classmethod
    def menu_tree(cls, app) -> tuple[ApplicationMenuNode, ...]:
        """Structured hamburger menu: top-level actions plus auto-discovered nested
        ``MenuBranch`` submenus, ordered by first appearance."""
        grouped: dict[type[MenuBranch], list[ApplicationMenuItem]] = {}
        order: list[ApplicationMenuItem | type[MenuBranch]] = []
        for command, label in cls.menu(app):
            leaf = ApplicationMenuItem(command, label)
            branch = MenuBranch.menu_branch.__func__(type(command))
            if branch is None:
                order.append(leaf)
            else:
                if branch not in grouped:
                    grouped[branch] = []
                    order.append(branch)
                grouped[branch].append(leaf)
        return tuple(
            ApplicationMenuBranch(item.branch_title, tuple(grouped[item]))
            if isinstance(item, type) and issubclass(item, MenuBranch)
            else item
            for item in order
        )



class ViewMenuAction(ViewMenu, ApplicationAction, declared_name=None):
    """An application action grouped under the View submenu."""


class BusMenuAction(BusMenu, ApplicationAction, declared_name=None):
    """An application action grouped under the Bus submenu."""


class NavigateMenuAction(NavigateMenu, ApplicationAction, declared_name=None):
    """An application action grouped under the Navigate submenu."""


class ApplicationMenuAction(InApplicationMenu, ApplicationAction, declared_name=None):
    """An application action listed in the top-level application menu."""


class ApplicationMenuWindowAction(OpensWindow, ApplicationMenuAction, declared_name=None):
    """A top-level application menu action that opens a window over the app."""


class SystemApplicationAction(System, ApplicationAction, declared_name=None):
    """A system-level application action omitted from user menus and the command palette."""


# Declaration order is the order of the menu and the palette.
class NewSessionAction(OmittedFromPalette, ApplicationAction):
    """Start this launch's session: its attached agent's, or a native thread."""

    # Used by NewSessionControl while no tab is shown and Textual's SoleNewSessionAction;
    # omitted from the hamburger menu and command palette so New thread is the single creation entry.

    async def apply(self, app) -> None:
        navigation = app.session_navigation
        await app.agent_binding.start_session(navigation, navigation.selected_project())


class NewThreadAction(ApplicationMenuAction):
    """Start a thread in the selected project."""

    async def apply(self, app) -> None:
        navigation = app.session_navigation
        navigation.open_thread_form(navigation.selected_project())


class ChannelsAction(NavigateMenuAction):
    """Reveal channels and focus the selected session."""

    keys = {InputMode: ("ctrl+s",)}

    async def apply(self, app) -> None:
        app.run_operation(ChannelsReveal, app.session_navigation.reveal)


class DirectMessagesAction(NavigateMenuAction):
    """Open the most recently selected direct conversation."""

    keys = {InputMode: ("ctrl+shift+d",)}

    async def apply(self, app) -> None:
        app.session_navigation.direct_messages()


class OpenBusAction(BusMenuAction):
    """Connect to this machine's bus or choose another machine."""

    title = "Switch bus"
    keys = {TextEntryMode: ("ctrl+shift+b",)}

    async def apply(self, app) -> None:
        app.open_bus_switcher()


class TextSizeAction(ViewMenuAction):
    """Open the nested message text size control (50-200%, 5% steps or exact value)."""

    title = "Text size"

    def label(self, app) -> str:
        return f"Text size · {app.settings.ui.message_font_scale}%"

    async def apply(self, app) -> None:
        app.open_text_size_control()


class ZoomInAction(ViewMenuAction):
    """Increase message text size by 5%."""

    title = "Zoom in text"
    keys = {TextEntryMode: ("ctrl+=", "ctrl+plus")}

    async def apply(self, app) -> None:
        app.adjust_message_font_scale(5)


class ZoomOutAction(ViewMenuAction):
    """Decrease message text size by 5%."""

    title = "Zoom out text"
    keys = {TextEntryMode: ("ctrl+-",)}

    async def apply(self, app) -> None:
        app.adjust_message_font_scale(-5)


class ResetZoomAction(ViewMenuAction):
    """Reset message text size to 100%."""

    title = "Reset text size"
    keys = {TextEntryMode: ("ctrl+0",)}

    async def apply(self, app) -> None:
        app.reset_message_font_scale()


class TeamAction(BusMenuAction, declared_name="team"):
    """Open the live team board, including teammates' orders and original evidence."""

    title = "Team board"
    keys = {TextEntryMode: ("f2",)}

    async def apply(self, app) -> None:
        await app.open_team_board()


class CommsServersAction(BusMenuAction, declared_name="comms_servers"):
    """Open the live ZMQ comms server browser showing server status and connected CLIs."""

    title = "ZMQ servers"

    async def apply(self, app) -> None:
        await app.open_comms_servers()


class TransferMenuAction(OpensWindow, ApplicationAction, MenuBranch):
    """Export wire history or import a thread through Core."""

    def __init__(self, kind: type[Transfer]) -> None:
        self.kind = kind

    @classmethod
    def offered(cls, app) -> Iterator[Self]:
        yield from (cls(kind) for kind in Transfer.members_with(Transfer))

    def label(self, app) -> str:
        return self.kind.title

    def description(self) -> str:
        return self.kind.description

    @classmethod
    def parse(cls, parameters: tuple[object, ...]) -> Self:
        if len(parameters) != 1:
            raise ValueError("transfer_menu requires one declared transfer kind")
        return cls(FieldCodec.decode(type[Transfer], parameters[0]))

    async def apply(self, app) -> None:
        app.open_transfer(self.kind)

    branch_title = "Import / Export"


class CommandPaletteAction(OmittedFromPalette, ApplicationMenuWindowAction, declared_name="open_command_palette"):
    """Search and run any command or jump to a thread or channel."""

    title = "Command palette"
    keys = {InputMode: ("ctrl+k",)}

    async def apply(self, app) -> None:
        await app.open_command_palette()


class SearchMessagesAction(OpensWindow, NavigateMenuAction):
    """Search full-text history across channels and direct messages."""

    title = "Search messages"
    keys = {InputMode: ("ctrl+shift+f",)}

    async def apply(self, app) -> None:
        await app.open_message_search()


class OpenCheckoutAction(OpenInMenu, ApplicationAction, declared_name=None):
    """Open the active checkout in an external desktop tool (detached, with stdio redirected)."""

    def available(self, app) -> bool:
        del app
        return host.has_desktop_tools

    async def apply(self, app) -> None:
        try:
            target = Path(app.active_checkout_path()).expanduser().resolve()
            if not target.exists():
                raise FileNotFoundError(f"Checkout path does not exist: {target}")
            argv, cwd, notice = self.resolve_command(target)
            subprocess.Popen(
                argv,
                cwd=cwd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )
        except OSError as error:
            app.show_error(error, self.title or "Open in")
            return
        app.show_info(notice, self.title or "Open in")

    env_vars: ClassVar[tuple[str, ...]] = ()

    def launcher_fallbacks(self) -> tuple[str, ...]:
        raise NotImplementedError

    def missing_launcher_message(self) -> str:
        raise NotImplementedError

    def command_argv(self, argv: list[str], target: Path) -> list[str]:
        return [*argv, str(target)]

    def command_cwd(self, target: Path) -> Path | None:
        return target

    def opened_notice(self, target: Path, argv: list[str]) -> str:
        return f"Opened {target} in {Path(argv[0]).name}"

    def resolve_command(self, target: Path) -> tuple[list[str], Path | None, str]:
        candidates = [raw for var in self.env_vars if (raw := (os.environ.get(var) or "").strip())]
        candidates.extend(self.launcher_fallbacks())
        for candidate in candidates:
            parts = shlex.split(candidate)
            if parts and (found := shutil.which(parts[0])):
                argv = [found, *parts[1:]]
                return self.command_argv(argv, target), self.command_cwd(target), self.opened_notice(target, argv)
        raise FileNotFoundError(self.missing_launcher_message())


class OpenInTerminalAction(OpenCheckoutAction):
    """Open a terminal in the active checkout or worktree."""

    title = "Terminal"
    env_vars = ("TERMINAL",)

    def command_argv(self, argv: list[str], target: Path) -> list[str]:
        del target
        return argv

    def launcher_fallbacks(self) -> tuple[str, ...]:
        return ("ghostty", "kitty", "alacritty", "wezterm", "st", "x-terminal-emulator", "xterm")

    def missing_launcher_message(self) -> str:
        return "No terminal emulator found (set $TERMINAL)."

    def opened_notice(self, target: Path, argv: list[str]) -> str:
        return f"Opened terminal in {target}"


class OpenInEditorAction(OpenCheckoutAction):
    """Open the active checkout or worktree in $VISUAL / $EDITOR."""

    title = "Editor"
    env_vars = ("VISUAL", "EDITOR")

    def launcher_fallbacks(self) -> tuple[str, ...]:
        return ("code", "cursor", "zed", host.file_manager_opener)

    def missing_launcher_message(self) -> str:
        return "Set $VISUAL or $EDITOR to open checkouts in an editor."


class OpenInFilesAction(OpenCheckoutAction):
    """Open the active checkout or worktree in the system file manager."""

    title = "File manager"

    def command_cwd(self, target: Path) -> Path | None:
        del target
        return None

    def launcher_fallbacks(self) -> tuple[str, ...]:
        return (host.file_manager_opener,)

    def missing_launcher_message(self) -> str:
        return f"No file manager launcher found ({host.file_manager_opener})"

    def opened_notice(self, target: Path, argv: list[str]) -> str:
        return f"Opened {target} in file manager"


class SettingsAction(ApplicationMenuWindowAction):
    """Edit persistent application preferences."""

    keys = {TextEntryMode: ("ctrl+comma",)}

    async def apply(self, app) -> None:
        await app.edit_settings()


class KeymapAction(ApplicationMenuWindowAction):
    """Browse keyboard shortcuts and change their keys for each editing mode."""

    keys = {TextEntryMode: ("f1",)}

    async def apply(self, app) -> None:
        await app.open_keymap_browser()


class WorkspaceKeyAction(ApplicationAction, declared_name=None):
    """A workspace command at a bare key: it precedes the editor's bindings only while the
    application, not a text field, takes keys (`ClientApplication.workspace_takes_keys`)."""

    def key_available(self, app) -> bool:
        return app.workspace_takes_keys()


class NavigateWorkspaceAction(NavigateMenu, WorkspaceKeyAction, declared_name=None):
    """A workspace-key action grouped under the Navigate submenu."""


class CycleTabAction(NavigateWorkspaceAction, declared_name=None):
    direction: Literal[-1, 1]

    async def apply(self, app) -> None:
        await SessionNavigate(self.direction).apply(app.session_navigation)


class NextTabAction(CycleTabAction):
    """Select the next tab."""

    keys = {ModalKeyMode: ("K",)}
    direction = +1


class PreviousTabAction(CycleTabAction):
    """Select the previous tab."""

    keys = {ModalKeyMode: ("J",)}
    direction = -1


class VisitedTabAction(NavigateWorkspaceAction, declared_name=None):
    direction: Literal[-1, 1]

    async def apply(self, app) -> None:
        app.tab_order.navigate(self.direction)


class VisitedBackAction(VisitedTabAction):
    """Return to the previously visited tab."""

    keys = {ModalKeyMode: ("H",)}
    direction = -1


class VisitedForwardAction(VisitedTabAction):
    """Go forward through visited tabs."""

    keys = {ModalKeyMode: ("L",)}
    direction = +1


class MoveTabAction(NavigateWorkspaceAction, declared_name=None):
    direction: Literal[-1, 1]

    async def apply(self, app) -> None:
        app.session_navigation.events.publish(SessionMove(app.selected_mode, self.direction))


class MoveTabLeftAction(MoveTabAction):
    """Move the selected tab left without selecting another tab."""

    keys = {ModalKeyMode: ("ctrl+shift+j",)}
    direction = -1


class MoveTabRightAction(MoveTabAction):
    """Move the selected tab right without selecting another tab."""

    keys = {ModalKeyMode: ("ctrl+shift+k",)}
    direction = +1


class CloseViewAction(NavigateWorkspaceAction):
    """Close this tab and select its surviving neighbor."""

    title = "Close tab"
    keys = {TextEntryMode: ("ctrl+w",)}

    def available(self, app) -> bool:
        return app.session_navigation.get(app.selected_mode) is not None

    async def apply(self, app) -> None:
        await app.session_navigation.close(app.selected_mode)


class QuitAction(
    ReplacesFrameworkAction,
    ApplicationMenuAction,
):
    """Save preferences and quit the application."""

    keys = {InputMode: ("ctrl+q",)}

    async def apply(self, app) -> None:
        app.application.quit()


class NewSessionControl:
    """The comms sidebar's first row, which starts a session: what it says and the action a
    press applies. Textual's `NewSessionButton` and Qt's `NewSessionRow` inherit it. While no
    tab is shown the sidebar holds the window where the welcome page stood, and the row starts
    this launch's session as the welcome's button did (`NewSessionAction`: the attached agent's,
    or a native thread); beside a tab it starts a thread in the selected project."""

    label = "+ New Thread"

    @staticmethod
    def action(app) -> ApplicationAction:
        return NewSessionAction() if app.sidebar_layout.alone else NewThreadAction()

    async def start_session(self, app) -> None:
        await self.action(app).apply(app)
