"""The user's own map of employers and roles (``core.feeds.board_index``): built when missing or old, then read locally.

The first search of the week downloads it; every profile and every later search use the same file. An old map still
says which employers to ask, so it is used when a new one cannot be built.
"""

from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

from ultron.core.feeds import board_index
from ultron.core.feeds.open_index import (
    MAX_PER_COMPANY_BROAD,
    MAX_POSTINGS_BROAD,
    POSTING_COLUMNS,
    TITLE_COLUMNS,
    IndexQuery,
    family_rows,
    index_rows,
    with_texts,
)
from ultron.infra import home
from ultron.infra.file_lock import open_file_lock
from ultron.infra.remote_parquet import RemoteParquet, RemoteParquetError
from ultron.stages.open_index import open_index_rows, row_positions

FILE = "board-map.parquet"
MAX_AGE_DAYS = 7.0
BUILD_SECONDS = 420.0
READ_SECONDS = 60.0
THIN_MARKET = 150  # postings; below it the search widens to the whole role family
MIN_ROWS = 2_000_000  # a smaller map means the publisher's files were incomplete


def _age_days(path: Path) -> float | None:
    try:
        return max(0.0, time.time() - path.stat().st_mtime) / 86_400
    except OSError:
        return None


def _build(path: Path) -> None:
    fresh = path.with_suffix(".new")
    try:
        with RemoteParquet(board_index.SOURCE_BASE, path.parent / "duckdb", timeout=BUILD_SECONDS) as session:
            try:
                sources = board_index.map_sources(json.loads(session.text(f"{board_index.SOURCE_BASE}/manifest.json")))
            except (ValueError, AttributeError) as exc:
                raise RemoteParquetError("manifest_unreadable") from exc
            session.run(board_index.build_sql(sources, fresh.as_posix()))
        with RemoteParquet(fresh.as_posix(), path.parent / "duckdb", timeout=READ_SECONDS) as built:
            if built.count() < MIN_ROWS:
                raise RemoteParquetError("map_incomplete")
        fresh.replace(path)
    finally:
        fresh.unlink(missing_ok=True)


def ensure_map() -> tuple[Path | None, str]:
    """``(path, error)``: the map, built now when it is missing or older than ``MAX_AGE_DAYS``."""
    path = home.ultron_home() / "toolkit" / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    error = ""
    try:
        # Two searches that start together build it once.
        with closing(open_file_lock(path.with_suffix(".lock"), exclusive=True, timeout=BUILD_SECONDS)):
            age = _age_days(path)
            if age is None or age > MAX_AGE_DAYS:
                _build(path)
    except (RemoteParquetError, OSError, sqlite3.Error) as exc:
        error = str(exc) or type(exc).__name__
    return (path if path.is_file() else None), error


def _titles(path: Path, queries: list[IndexQuery]) -> list[dict]:
    with RemoteParquet(path.as_posix(), path.parent / "duckdb", timeout=READ_SECONDS) as boards:
        return list({row["row"]: row for query in queries
                     for row in boards.rows(TITLE_COLUMNS, query.where, list(query.params))}.values())


def _read(profile: dict, path: Path) -> list[dict]:
    # Choosing among thousands of titles takes a while on a slow machine: it does not count as reading time.
    wanted = family_rows(profile, _titles(path, board_index.index_queries(profile)), broad=True)
    nouns = board_index.family_noun_groups(profile)
    if len(wanted) < THIN_MARKET and nouns:
        # Few postings use the profile's own titles: add the others with its noun ("Web Analyst"). Most are other jobs,
        # so ``ultron find`` shows only those whose text proves the role (``core.rules.role_evidence``).
        wider = family_rows(profile, _titles(path, board_index.index_queries(profile, nouns)), broad=True)
        wanted = list(dict.fromkeys((*wanted, *wider)))
    if not wanted:
        return []
    with RemoteParquet(path.as_posix(), path.parent / "duckdb", timeout=READ_SECONDS) as boards:
        postings = boards.rows(POSTING_COLUMNS, row_positions(wanted), [])
    return with_texts(index_rows(profile, postings, per_company=MAX_PER_COMPANY_BROAD, limit=MAX_POSTINGS_BROAD,
                                 whole_country=True), [])


def map_rows(profile: dict) -> tuple[dict, list[dict]]:
    """``(status, rows)`` of the map for ``profile``, or of the public snapshot when there is no map to read."""
    if not board_index.index_queries(profile):
        return {"status": "no_query"}, []
    path, error = ensure_map()
    try:
        if path is not None:
            built = datetime.fromtimestamp(path.stat().st_mtime, UTC).date().isoformat()
            rows = _read(profile, path)
            return {"status": "ok", "employers_from": built, **({"map_error": error} if error else {})}, rows
    except (RemoteParquetError, OSError) as exc:
        error = str(exc) or type(exc).__name__
    status, rows = open_index_rows(profile, broad=True)
    return {**status, "map_error": error}, rows
