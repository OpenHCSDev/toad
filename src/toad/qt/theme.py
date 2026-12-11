"""The colour schemes `ui.theme` names on Qt: the catalog's schemes Qt can draw."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Mapping
from pathlib import Path

from PySide6.QtCore import QFileSystemWatcher, QTimer
from ui_theme.catalog import SCHEMES
from ui_theme.scheme import ColourScheme
from ui_theme.wal import WalFile


class WalThemeFollower(ABC):
    """A Qt application whose selected pywal theme follows the palette file live.

    pywal may rewrite ``colors.json`` in place or replace it. Watching both the file and
    its directory covers both operations; the one-shot timer coalesces pywal's write burst
    and reads only after it settles. If the cache directory does not exist yet, its nearest
    existing parent is watched until pywal creates it.
    """

    WAL_SETTLE_MS = 50

    @property
    @abstractmethod
    def follows_wal(self) -> bool:
        """Whether a pywal change should repaint this application."""

    @abstractmethod
    def follow_theme(self) -> None:
        """Apply the theme currently selected by the application."""

    def start_following_wal(self, environment: Mapping[str, str]) -> None:
        self._wal_file = (WalFile.directory(environment) / WalFile.NAME).resolve()
        self._wal_watcher = QFileSystemWatcher()
        self._wal_watcher.fileChanged.connect(self._wal_path_changed)
        self._wal_watcher.directoryChanged.connect(self._wal_path_changed)
        self._wal_settle = QTimer()
        self._wal_settle.setSingleShot(True)
        self._wal_settle.setInterval(self.WAL_SETTLE_MS)
        self._wal_settle.timeout.connect(self._follow_wal_change)
        self._sync_wal_watch()

    def _wal_watch_directory(self) -> Path:
        directory = self._wal_file.parent
        while not directory.exists():
            directory = directory.parent
        return directory

    def _sync_wal_watch(self) -> None:
        directory = str(self._wal_watch_directory())
        watched_directories = set(self._wal_watcher.directories())
        watched_files = set(self._wal_watcher.files())
        for watched in watched_directories - {directory}:
            self._wal_watcher.removePath(watched)
        if directory not in watched_directories and not self._wal_watcher.addPath(directory):
            raise OSError(f"Qt could not watch pywal's directory {directory}")

        wal_file = str(self._wal_file)
        wanted_files = {wal_file} if self._wal_file.is_file() else set()
        for watched in watched_files - wanted_files:
            self._wal_watcher.removePath(watched)
        for wanted in wanted_files - watched_files:
            if not self._wal_watcher.addPath(wanted):
                raise OSError(f"Qt could not watch pywal's palette {wanted}")

    def _wal_path_changed(self, _path: str) -> None:
        self._sync_wal_watch()
        self._wal_settle.start()

    def _follow_wal_change(self) -> None:
        self._sync_wal_watch()
        if self.follows_wal:
            self.follow_theme()


def offered_schemes(environment: Mapping[str, str]) -> dict[str, ColourScheme]:
    """ui_theme's catalog, and pywal's palette once pywal has written it, by name.

    A scheme drawn in the terminal's own colours (`ColourScheme.from_terminal`: ansi-dark,
    ansi-light) is offered only where a terminal answers its palette; Qt has no terminal to
    ask, so it never offers one. A saved `ui.theme` naming one (the TUI chose it in the shared
    toad.json) takes `follow_theme`'s not-offered path: a warning, and the current scheme kept."""
    offered = {scheme.name: scheme for scheme in SCHEMES if not scheme.from_terminal}
    wal = WalFile.directory(environment) / WalFile.NAME
    if wal.is_file():
        scheme = WalFile.read(wal).scheme
        offered[scheme.name] = scheme
    return offered


def current_scheme(environment: Mapping[str, str]) -> ColourScheme:
    """Toad's default theme: pywal's palette once pywal has written it, else Textual's dark.
    The window opens in it; the saved `ui.theme` is then applied with every other setting."""
    wal = WalFile.directory(environment) / WalFile.NAME
    return WalFile.read(wal).scheme if wal.is_file() else SCHEMES[0]
