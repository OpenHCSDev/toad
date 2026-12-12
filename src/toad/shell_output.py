"""Shell output owns its model independently of an optional mounted terminal."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from live_surfaces.terminal import ansi


class ShellOutput(ABC):
    @abstractmethod
    def detach(self) -> None: ...


@dataclass
class ShellCommandOutput(ShellOutput):
    command: str

    def detach(self) -> None:
        pass


class ShellTerminalOutput(ShellOutput):
    """The original ANSI state survives; a Terminal only projects that state."""

    def __init__(self, state: ansi.TerminalState) -> None:
        self.state = state
        self.finalized = False
        self.terminal = None

    @property
    def attached(self) -> bool:
        return self.terminal is not None

    def attach(self, terminal) -> None:
        """Borrow a native terminal; the output retains its original model."""
        self.terminal = terminal
        terminal.set_state(self.state)
        terminal.update_size(terminal.width, terminal.height)
        terminal.set_write_to_stdin(self.state.write_stdin)
        terminal.project_state(ansi.WholeTerminal())
        if self.finalized:
            terminal.finalize()

    def project(self, damage: ansi.TerminalDamage) -> None:
        if self.terminal is not None:
            self.terminal.project_state(damage)
            if self.finalized:
                self.terminal.finalize()

    def focus(self) -> None:
        if self.terminal is not None:
            self.terminal.focus(scroll_visible=False)

    def finalize(self) -> None:
        self.finalized = True
        self.state.show_cursor = False
        self.project(ansi.WholeTerminal())

    def detach(self) -> None:
        self.terminal = None
