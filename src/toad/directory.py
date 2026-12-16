from __future__ import annotations

import asyncio
from itertools import filterfalse
from pathlib import Path

from toad.path_filter import PathFilter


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
