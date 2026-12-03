"""Per-request DB handles and `Services` facade (§E1, §E3, T-SVC-04)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from studio.config.loader import AppConfig, load_all
from studio.core.clock import Clock, SystemClock
from studio.core.ids import Ids, UlidIds
from studio.db.connection import Database
from studio.db.repos import StudioRepos, build_repos


class ReadOnlyHandle:
    """Query-only DB accessor enforcing `PRAGMA query_only = ON` (T-SVC-04)."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            conn.execute("PRAGMA foreign_keys = ON")
            yield conn
        finally:
            conn.close()


class WriteHandle:
    """Read-write DB + repos accessor, opened fresh per action."""

    def __init__(self, db_path: Path, clock: Clock, ids: Ids) -> None:
        self._db_path = Path(db_path)
        self.db = Database(self._db_path)
        self.clock = clock
        self.ids = ids

    @property
    def repos(self) -> StudioRepos:
        return build_repos(self.db, self.clock, self.ids)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        with self.db.connect() as conn:
            yield conn


class Services:
    """Application-layer facade built per request/command, never cached across reruns."""

    def __init__(
        self,
        home: Path,
        *,
        config: AppConfig | None = None,
        clock: Clock | None = None,
        ids: Ids | None = None,
    ) -> None:
        self.home = Path(home).resolve()
        self.config: AppConfig = config if config is not None else load_all(self.home)
        self.clock: Clock = clock if clock is not None else SystemClock()
        self.ids: Ids = ids if ids is not None else UlidIds()
        self.db_path = Path(self.config.settings.paths.db)
        self.read = ReadOnlyHandle(self.db_path)
        self.write = WriteHandle(self.db_path, self.clock, self.ids)

    @property
    def settings(self) -> Any:
        return self.config.settings
