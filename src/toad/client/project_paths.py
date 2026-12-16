"""A path search over a project's paths, with no toolkit: Textual's PathSearch (the @
completion and its file picker) and Qt's QtPathSearch inherit it and draw what it answers.

The listing is what git does not ignore under the root, each path spelled relative to it (a
directory with a trailing slash), shallow paths first, and ranked against what was typed
by `PathSearchRanking`.
"""

from __future__ import annotations

import asyncio
import re
from collections import OrderedDict
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Sequence

from toad.client.fuzzy import FuzzySearch
from toad.fuzzy_index import FuzzyIndex
from toad.path_filter import PathFilter
from itertools import filterfalse


def _partition_dirs(paths: list[Path]) -> tuple[list[Path], list[Path]]:
    """Split ``paths`` into ``(files, directories)``."""
    files: list[Path] = []
    directories: list[Path] = []
    for path in paths:
        (directories if path.is_dir() else files).append(path)
    return files, directories

def _scan_directory(
    root: Path, path_filter: PathFilter | None = None
) -> tuple[list[Path], list[Path]]:
    """Perform a directory scan (done in a thread), returning ``(files, directories)``."""
    try:
        paths = list(root.iterdir())
    except IOError:
        paths = []
    if path_filter is not None:
        paths = list(filterfalse(path_filter.match, paths))
    try:
        return _partition_dirs(paths)
    except IOError:
        return [], []

async def _scan_worker(
    queue: asyncio.Queue[Path],
    results: list[Path],
    path_filter: PathFilter | None,
    add_directories: bool,
) -> None:
    while True:
        try:
            scan_path = await queue.get()
        except asyncio.QueueShutDown:
            break
        paths, dir_paths = await asyncio.to_thread(_scan_directory, scan_path, path_filter)
        if add_directories:
            results.extend(dir_paths)
        results.extend(paths)
        try:
            for path in dir_paths:
                await queue.put(path)
        except asyncio.QueueShutDown:
            break
        queue.task_done()

async def scan(
    root: Path,
    *,
    max_simultaneous: int = 5,
    path_filter: PathFilter | None = None,
    add_directories: bool = False,
    max_duration: float | None = 5.0,
) -> list[Path]:
    """Scan a directory for paths."""
    queue: asyncio.Queue[Path] = asyncio.Queue()
    results: list[Path] = []
    tasks: list[asyncio.Task] = []
    try:
        await queue.put(root)
        tasks = [
            asyncio.create_task(_scan_worker(queue, results, path_filter, add_directories))
            for _ in range(max_simultaneous)
        ]
        if max_duration is not None:
            try:
                async with asyncio.timeout(max_duration):
                    await queue.join()
            except asyncio.TimeoutError:
                pass
        else:
            await queue.join()
    finally:
        queue.shutdown(immediate=True)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return results

if __name__ == "__main__":
    import asyncio

    import contextlib
    from time import perf_counter
    from typing import Generator

    @contextlib.contextmanager
    def timer(subject: str = "time") -> Generator[None, None, None]:
        """print the elapsed time. (only used in debugging)"""
        start = perf_counter()
        yield
        elapsed = perf_counter() - start
        elapsed_ms = elapsed
        print(f"{subject} elapsed {elapsed_ms:.4f}s")

    from toad.path_filter import PathFilter

    scan_path = Path("~/projects/textual").expanduser()

    path_filter = PathFilter.from_git_root(scan_path)

    async def run():
        with timer("scan"):
            return await scan(scan_path, path_filter=path_filter)

    paths = asyncio.run(run())
    print(len(paths))



class PathFuzzySearch(FuzzySearch):
    @classmethod
    @lru_cache(maxsize=1024)
    def get_first_letters(cls, candidate: str) -> frozenset[int]:
        return frozenset(
            {
                0,
                *[match.start() + 1 for match in re.finditer(r"/", candidate)],
            }
        )

    def score(self, candidate: str, positions: Sequence[int]) -> float:
        score = super().score(candidate, positions)
        if positions[0] > candidate.rfind("/"):
            score *= 2
        return score


@dataclass(frozen=True)
class PathMatch:
    score: float
    offsets: Sequence[int]
    path: str


class PathSearchRanking:
    """Own the index, scorer and cache; a captured candidate set is cache identity."""

    CACHE_MAX = 1024

    def __init__(self) -> None:
        self.index = FuzzyIndex()
        self.scorer = PathFuzzySearch(case_sensitive=False)
        self.cache: OrderedDict[tuple[str, tuple[str, ...]], list[PathMatch]] = OrderedDict()

    async def update_paths(self, paths: list[str]) -> None:
        await self.index.update_paths(paths)
        self.cache.clear()

    async def search(self, text: str) -> list[PathMatch]:
        key = (text, tuple(await self.index.search(text)))
        if (scores := self.cache.get(key)) is not None:
            self.cache.move_to_end(key)
            return scores
        scores = await asyncio.to_thread(self.score, key[0], key[1])
        self.cache[key] = scores
        if len(self.cache) > self.CACHE_MAX:
            self.cache.popitem(last=False)
        return scores

    def score(self, text: str, candidates: tuple[str, ...]) -> list[PathMatch]:
        matches = [PathMatch(*self.scorer.match(text, path), path) for path in candidates]
        return sorted((match for match in matches if match.score), key=lambda match: match.score, reverse=True)


class ProjectPathSearch:
    """One project root's listing and its ranking. A plain mixin: Textual's widget
    metaclass refuses an ABC base and Qt's shiboken metaclass clashes with one."""

    root: Path
    ranking: PathSearchRanking
    path_filter: PathFilter | None = None

    def start_path_search(self, root: Path) -> None:
        self.root = root
        self.ranking = PathSearchRanking()

    async def scan_paths(self, *, add_directories: bool) -> list[Path]:
        """Every path git does not ignore under the root, absolute."""
        root = self.root
        self.path_filter = await asyncio.to_thread(PathFilter.from_git_root, root)
        paths = await scan(root, path_filter=self.path_filter, add_directories=add_directories)
        return await asyncio.to_thread(lambda: [path.absolute() for path in paths])

    def spell_paths(self, paths: list[Path]) -> list[str]:
        """Each path relative to the root, a directory with a trailing slash, shallow first."""
        spellings = sorted(
            (str(path.relative_to(self.root)) + ("/" if path.is_dir() else "") for path in paths),
            key=str.lower)
        spellings.sort(key=lambda spelling: spelling.count("/"))
        return spellings

    async def rank_paths(self, spellings: list[str]) -> None:
        """Rank these spellings from now on."""
        await self.ranking.update_paths(spellings)

    async def ranked(self, text: str) -> list[str]:
        return [match.path for match in await self.ranking.search(text)]

    def search(self, text: str):
        """Filter and show ranked project paths for ``text``."""
        raise NotImplementedError
