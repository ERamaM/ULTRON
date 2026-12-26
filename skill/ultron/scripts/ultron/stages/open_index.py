"""Postings of the public employer-board index for a profile, read once a day and cached (``core.feeds.open_index``).

Separate passes keep the download small: the first reads only the titles of the profile's market, the second the other
columns of the titles that fit, and the last the text of the few whose page needs a browser. A failure costs this
source and nothing else: every search goes on without it.
"""

from __future__ import annotations

import json
import os
import time

from ultron.core.feeds import board_index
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
COMPACT_CACHE_NAME = "board_index"
COMPACT_ENV = "ULTRON_BOARD_INDEX"  # another copy of the compact index: an https URL or a local file


def _at(positions: list[int]) -> str:
    # Positions are integers DuckDB returned; written in the query, they let it skip the other row groups.
    return f"file_row_number IN ({', '.join(str(int(row)) for row in positions)})"


def _read(profile: dict, query: IndexQuery, timeout: float, broad: bool) -> list[dict]:
    with RemoteParquet(SNAPSHOT_URL, home.ultron_home() / "toolkit" / "duckdb", timeout=timeout) as snapshot:
        wanted = family_rows(profile, snapshot.rows(TITLE_COLUMNS, query.where, list(query.params)), broad=broad)
        if not wanted:
            return []
        postings = snapshot.rows(POSTING_COLUMNS, _at(wanted), [])
        if broad:  # the texts are read later, batch by batch
            return with_texts(index_rows(profile, postings, per_company=MAX_PER_COMPANY_BROAD,
                                         limit=MAX_POSTINGS_BROAD, whole_country=True), [])
        rows = index_rows(profile, postings)
        unreadable = text_positions(rows)
        return with_texts(rows, snapshot.rows(TEXT_COLUMNS, _at(unreadable), []) if unreadable else [])


def _read_compact(profile: dict, source: str) -> list[dict]:
    with RemoteParquet(source, home.ultron_home() / "toolkit" / "duckdb", timeout=TIMEOUT_SECONDS) as index:
        titles = {row["row"]: row for query in board_index.index_queries(profile)
                  for row in index.rows(TITLE_COLUMNS, query.where, list(query.params))}
        wanted = family_rows(profile, list(titles.values()), broad=True)
        postings = index.rows(POSTING_COLUMNS, _at(wanted), []) if wanted else []
    rows = index_rows(profile, postings, per_company=MAX_PER_COMPANY_BROAD, limit=MAX_POSTINGS_BROAD, whole_country=True)
    return with_texts(rows, [])


def board_index_rows(profile: dict) -> tuple[dict, list[dict]]:
    """``(status, rows)`` of the compact index for ``profile``, or of the public snapshot when it cannot be read."""
    if not board_index.index_queries(profile):
        return {"status": "no_query"}, []
    source = os.environ.get(COMPACT_ENV, "").strip() or board_index.INDEX_URL
    key = json.dumps([source, profile], ensure_ascii=False, sort_keys=True, default=str)
    try:
        rows, status = cached_rows(COMPACT_CACHE_NAME, key, TTL_HOURS, lambda: _read_compact(profile, source))
        return {"status": status}, rows
    except (RemoteParquetError, OSError) as exc:
        status, rows = open_index_rows(profile, broad=True)
        return {**status, "compact_index_error": str(exc) or type(exc).__name__}, rows


def read_texts(rows: list[dict]) -> list[dict]:
    """``rows`` with the text the index holds for each; raises ``RemoteParquetError`` when it cannot be read."""
    missing = [row["index_row"] for row in rows if not row.get("description")]
    if not missing:
        return rows
    with RemoteParquet(SNAPSHOT_URL, home.ultron_home() / "toolkit" / "duckdb", timeout=TIMEOUT_SECONDS) as snapshot:
        read = with_texts(rows, snapshot.rows(TEXT_COLUMNS, _at(missing), []))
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
