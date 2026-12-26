"""Postings of the public employer-board index for a profile, read once a day and cached (``core.feeds.open_index``).

Separate passes keep the download small: the first reads only the titles of the profile's market, the second the other
columns of the titles that fit, and the last the text of the few whose page needs a browser. A failure costs this
source and nothing else: every search goes on without it.
"""

from __future__ import annotations

import json
import time

from ultron.core.feeds.open_index import (
    MAX_PER_COMPANY_BROAD,
    MAX_POSTINGS_BROAD,
    POSTING_COLUMNS,
    SNAPSHOT_URL,
    TEXT_COLUMNS,
    TITLE_COLUMNS,
    IndexQuery,
    family_rows,
    index_query,
    index_rows,
    text_positions,
    with_texts,
)
from ultron.infra import home
from ultron.infra.remote_parquet import RemoteParquet, RemoteParquetError
from ultron.stages.role_feeds import cached_rows

TTL_HOURS = 12.0
TIMEOUT_SECONDS = 150.0
CACHE_NAME = "open_index"


def row_positions(positions: list[int]) -> str:
    """The SQL condition that picks these rows of a file."""
    # Positions are integers DuckDB returned; written in the query, they let it skip the other row groups.
    return f"file_row_number IN ({', '.join(str(int(row)) for row in positions)})"


def _read(profile: dict, query: IndexQuery, timeout: float, broad: bool) -> list[dict]:
    with RemoteParquet(SNAPSHOT_URL, home.ultron_home() / "toolkit" / "duckdb", timeout=timeout) as snapshot:
        wanted = family_rows(profile, snapshot.rows(TITLE_COLUMNS, query.where, list(query.params)), broad=broad)
        if not wanted:
            return []
        postings = snapshot.rows(POSTING_COLUMNS, row_positions(wanted), [])
        if broad:  # the texts are read later, batch by batch
            return with_texts(index_rows(profile, postings, per_company=MAX_PER_COMPANY_BROAD,
                                         limit=MAX_POSTINGS_BROAD, whole_country=True), [])
        rows = index_rows(profile, postings)
        unreadable = text_positions(rows)
        return with_texts(rows, snapshot.rows(TEXT_COLUMNS, row_positions(unreadable), []) if unreadable else [])


def read_texts(rows: list[dict]) -> list[dict]:
    """``rows`` with the text the index holds for each; raises ``RemoteParquetError`` when it cannot be read."""
    missing = [row["index_row"] for row in rows if not row.get("description")]
    if not missing:
        return rows
    with RemoteParquet(SNAPSHOT_URL, home.ultron_home() / "toolkit" / "duckdb", timeout=TIMEOUT_SECONDS) as snapshot:
        read = with_texts(rows, snapshot.rows(TEXT_COLUMNS, row_positions(missing), []))
    return [{**new, "description": new.get("description") or old.get("description", "")}
            for new, old in zip(read, rows, strict=True)]


def open_index_rows(profile: dict, *, deadline: float | None = None, broad: bool = False) -> tuple[dict, list[dict]]:
    """``(status, rows)`` of the index for ``profile``. ``deadline`` is a ``time.monotonic()`` instant.

    ``broad`` also returns titles outside the role family that name the profile's words (``family_rows``).
    """
    query = index_query(profile)
    if query is None:
        return {"status": "no_query"}, []
    timeout = TIMEOUT_SECONDS if deadline is None else min(TIMEOUT_SECONDS, deadline - time.monotonic())
    # The rows are already chosen by the profile's cities, exclusions and levels, so any change to it reads again.
    key = json.dumps([SNAPSHOT_URL, query.where, query.params, broad, profile], ensure_ascii=False, sort_keys=True, default=str)
    try:
        rows, status = cached_rows(CACHE_NAME, key, TTL_HOURS, lambda: _read(profile, query, timeout, broad))
    except RemoteParquetError as exc:
        return {"status": "failed", "error": str(exc)}, []
    except OSError as exc:
        return {"status": "failed", "error": type(exc).__name__}, []
    return {"status": status}, rows
