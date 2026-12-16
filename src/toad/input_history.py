"""Input history cases own durable paths, draft, cursor and navigation."""
from abc import abstractmethod
import hashlib
from pathlib import Path
from typing import Literal, cast

from metaclass_registry.declared_family import DeclaredFamily
from dataclasses import asdict, dataclass
import asyncio
import json
from time import time
import rich.repr
from collections import defaultdict
from typing import Iterable



class Complete:
    """Stores substrings and their potential completions."""

    def __init__(self) -> None:
        self._words: set[str] = set()
        self._word_map: defaultdict[str, set[str]] = defaultdict(set)

    def add_words(self, words: Iterable[str]) -> None:
        """Add word(s) word map.

        Args:
            words: Iterable of words to add.
        """
        self._words.update(words)
        word_map = self._word_map
        for word in words:
            for index in range(1, len(word)):
                word_map[word[:index]].add(word[index:])

    def __call__(self, word: str) -> list[str]:
        if word in self._words:
            return []
        return sorted(self._word_map.get(word, []), key=len, reverse=True)

if __name__ == "__main__":
    complete = Complete()
    complete.add_words(["ls", "ls -al", "echo 'hello'"])

    print(complete("l"))

    from rich import print

    print(complete._word_map)

@dataclass(frozen=True, slots=True)
class HistoryEntry:
    """An entry in the history file."""

    input: str
    timestamp: float

@rich.repr.auto
class History:
    """Manages a history file."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lines: list[str] = []
        self._opened: bool = False
        self._current: str | None = None
        self.complete = Complete()
        self._append_lock = asyncio.Lock()
        self._open_lock = asyncio.Lock()

    def __rich_repr__(self) -> rich.repr.Result:
        yield self.path

    @property
    def current(self) -> str | None:
        return self._current

    @current.setter
    def current(self, current: str) -> None:
        self._current = current

    @property
    def size(self) -> int:
        return len(self._lines)

    async def open(self) -> bool:
        async with self._open_lock:
            return await self._open()

    async def _open(self) -> bool:
        """Open the history file, read initial lines.

        Returns:
            `True` if lines were read, otherwise `False`.
        """
        if self._opened:
            return True

        def read_history() -> bool:
            """Read the history file (in a thread).

            Returns:
                `True` on success.
            """
            self.path.touch(exist_ok=True)
            with self.path.open("r") as history_file:
                self._lines = history_file.readlines()

            inputs: list[str] = []
            for line in self._lines:
                if (input := json.loads(line).get("input")) is not None:
                    inputs.append(input.split(" ", 1)[0])
            self.complete.add_words(inputs)
            return True

        self._opened = await asyncio.to_thread(read_history)
        return self._opened

    async def append(self, input: str) -> bool:
        async with self._append_lock:
            return await self._append(input)

    async def _append(self, input: str) -> bool:
        """Append a history entry.

        Args:
            text: Text in the history.
            shell: Boolean that indicates if the text is shell (`True`) or prompt (`False`).

        Returns:
            `True` on success.
        """

        if not input:
            return True
        self.complete.add_words([input.split(" ")[0]])

        def write_line() -> bool:
            """Append a line to the history.

            Returns:
                `True` on success. Write failures propagate.
            """
            history_entry = HistoryEntry(input, time())
            line = json.dumps(asdict(history_entry))
            with self.path.open("a") as history_file:
                history_file.write(f"{line}\n")
            self._lines.append(line)
            return True

        if not self._opened:
            await self.open()

        return await asyncio.to_thread(write_line)

    async def get_entry(self, index: int) -> HistoryEntry:
        """Get a history entry via its index.

        Args:
            index: Index of entry. 0 for the last entry, negative indexes for previous entries.

        Returns:
            A history entry dict.
        """
        if index > 0:
            raise IndexError("History indices must be 0 or negative.")
        if not self._opened:
            await self.open()

        if index == 0:
            return HistoryEntry(self.current or "", time())
        try:
            entry_line = self._lines[index]
        except IndexError:
            raise IndexError(f"No history entry at index {index}")
        history_entry = HistoryEntry(**json.loads(entry_line))
        return history_entry

class InputHistory(History, DeclaredFamily, affix="InputHistory"):
    def __init__(self, directory: Path, scope: str):
        super().__init__(self.history_path(directory, scope))
        self.index = 0

    @classmethod
    @abstractmethod
    def history_path(cls, directory: Path, scope: str) -> Path: ...

    @abstractmethod
    def skips(self, entry: HistoryEntry, reference: str) -> bool: ...

    def bound(self, directory: Path, scope: str):
        if self.path == self.history_path(directory, scope):
            return self
        return type(self)(directory, scope)

    def reset(self) -> None:
        self.current = None
        self.index = 0

    async def record(self, text: str) -> bool:
        self.reset()
        return await self.append(text)

    async def navigate(self, direction: Literal[-1, 1], draft: str) -> HistoryEntry:
        await self.open()
        if self.index == 0:
            self.current = draft
            reference = ""
        else:
            reference = (await self.get_entry(self.index)).input
        while True:
            next_index = min(0, max(-self.size, self.index + direction))
            if next_index == self.index:
                return await self.get_entry(self.index)
            self.index = next_index
            entry = await self.get_entry(self.index)
            if self.index in (0, -self.size) or not self.skips(entry, reference):
                return entry

    def present(self, prompt, entry: HistoryEntry) -> None:
        prompt.text = entry.input


class PromptInputHistory(InputHistory):
    @classmethod
    def history_path(cls, directory, scope):
        if not scope:
            return directory / "prompt_history.jsonl"
        digest = hashlib.sha256(scope.encode()).hexdigest()[:16]
        return directory / f"prompt_history-{digest}.jsonl"

    def skips(self, entry, reference):
        return False


class ShellInputHistory(InputHistory):
    @classmethod
    def history_path(cls, directory, scope):
        return directory / "shell_history.jsonl"

    def skips(self, entry, reference):
        return entry.input == reference

    def present(self, prompt, entry):
        super().present(prompt, entry)
        prompt.shell_mode = True


class InputHistories:
    """The same history/cursor owners survive optional view replacement."""
    def __init__(self, directory: Path, scope: str):
        self.directory, self.scope = directory, scope
        self.histories = self._create_histories()

    def _create_histories(self):
        return {member: member(self.directory, self.scope)
                for member in InputHistory.members_with(InputHistory)}

    def history[T: InputHistory](self, kind: type[T]) -> T:
        return cast(T, self.histories[kind])

    @property
    def prompt(self) -> PromptInputHistory:
        return self.history(PromptInputHistory)

    @property
    def shell(self) -> ShellInputHistory:
        return self.history(ShellInputHistory)

    def bind_scope(self, scope: str) -> None:
        if scope == self.scope:
            return
        self.scope = scope
        self.histories = {kind: history.bound(self.directory, scope)
                          for kind, history in self.histories.items()}

    def bind_project(self, directory: Path) -> None:
        self.directory = directory
        self.histories = self._create_histories()
