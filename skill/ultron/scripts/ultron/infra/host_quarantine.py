"""Durable exact-host request reservations for strict source quarantine."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from ultron.infra.http_errors import HostBlocked, RequestBudgetExceeded


@dataclass(slots=True)
class HostAttempt:
    """Whether a reserved attempt reached dispatch and returned a permitted response."""

    dispatched: bool = False
    permitted: bool = False


class HostQuarantine:
    """Prevent a strict run from revisiting hosts with blocked or unfinished attempts."""

    def __init__(self, path: Path, blocked_hosts: Iterable[str] = ()) -> None:
        self._path = path
        self._initialization_error: sqlite3.Error | None = None
        try:
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("CREATE TABLE IF NOT EXISTS hosts (name TEXT PRIMARY KEY NOT NULL, blocked INTEGER NOT NULL)")
                db.executemany(
                    "INSERT INTO hosts VALUES (?, 1) ON CONFLICT(name) DO UPDATE SET blocked = 1",
                    ((host,) for host in blocked_hosts),
                )
        except sqlite3.Error as exc:
            self._initialization_error = exc

    @contextmanager
    def reserve(self, host: str) -> Iterator[HostAttempt]:
        """Commit a claim before dispatch, retaining it if completion cannot be proved."""
        if self._initialization_error is not None:
            raise _unavailable(host) from self._initialization_error
        try:
            with closing(sqlite3.connect(self._path)) as db, db:
                added = db.execute(
                    "INSERT INTO hosts VALUES (?, 0) ON CONFLICT(name) DO NOTHING", (host,),
                ).rowcount
        except sqlite3.Error as exc:
            raise _unavailable(host) from exc
        if not added:
            raise HostBlocked(host)
        attempt = HostAttempt()
        try:
            yield attempt
        finally:
            if not attempt.dispatched or attempt.permitted:
                try:
                    with closing(sqlite3.connect(self._path)) as db, db:
                        db.execute("DELETE FROM hosts WHERE name = ? AND blocked = 0", (host,))
                except sqlite3.Error as exc:
                    raise _unavailable(host) from exc


def _unavailable(host: str) -> RequestBudgetExceeded:
    return RequestBudgetExceeded("strict host quarantine unavailable", scope="host", host=host)
