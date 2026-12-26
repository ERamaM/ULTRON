"""Read selected columns and rows of a public Parquet file over HTTP, without downloading the whole file.

DuckDB asks only for the byte ranges a query needs. It is imported on first use, and its HTTP extension is kept under
``ULTRON_HOME`` so nothing is written to the user's own DuckDB folder.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Self

THREADS = 8
# The file is outside data: these bound what one query may bring into memory and into the caller's cache.
MEMORY_LIMIT = "2GB"
MAX_ROWS = 300_000
MAX_CELL_CHARS = 40_000
MAX_TOTAL_CHARS = 100_000_000
FETCH_ROWS = 1_000


class RemoteParquetError(Exception):
    """The file could not be read: no DuckDB, no network, a changed schema, too much data or a spent time allowance."""


class RemoteParquet:
    """One read-only session on a Parquet file, bounded by ``timeout`` seconds in total."""

    def __init__(self, source: str, extension_dir: Path, *, timeout: float) -> None:
        self.source, self._extension_dir, self._timeout = source, extension_dir, timeout
        self._timed_out = False

    def __enter__(self) -> Self:
        try:
            import duckdb
        except ImportError as exc:
            raise RemoteParquetError("duckdb_missing") from exc
        self._errors = duckdb.Error
        if self._timeout <= 0:
            raise RemoteParquetError("timeout")
        self._extension_dir.mkdir(parents=True, exist_ok=True)
        self._conn = duckdb.connect(config={"extension_directory": str(self._extension_dir), "threads": THREADS,
                                          "memory_limit": MEMORY_LIMIT})
        self._timer = threading.Timer(self._timeout, self._interrupt)
        self._timer.daemon = True
        self._timer.start()
        try:
            self._execute("SET enable_progress_bar = false")  # it would mix with the JSON on stdout
            if self.source.startswith("https://"):
                self._execute("INSTALL httpfs")
                self._execute("LOAD httpfs")
                self._execute("SET enable_http_metadata_cache = true")
        except RemoteParquetError:
            self.__exit__()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        self._timer.cancel()
        self._conn.close()

    def _interrupt(self) -> None:
        self._timed_out = True
        self._conn.interrupt()

    def text(self, url: str) -> str:
        """The content of a small public text file."""
        return str(self._execute("SELECT content FROM read_text(?)", [url]).fetchone()[0])

    def count(self) -> int:
        """The number of rows of the file."""
        return int(self._execute("SELECT count(*) FROM read_parquet(?)", [self.source]).fetchone()[0])

    def run(self, sql: str) -> None:
        """Run one statement written by the caller, without outside text in it."""
        self._execute(sql)

    def _execute(self, sql: str, params: list[Any] | None = None):
        if self._timed_out:
            raise RemoteParquetError("timeout")
        try:
            return self._conn.execute(sql, params or [])
        except self._errors as exc:
            raise RemoteParquetError("timeout" if self._timed_out else type(exc).__name__) from exc

    def rows(self, columns: tuple[str, ...], where: str, params: list[Any]) -> list[dict[str, Any]]:
        """The ``columns`` of the rows where ``where`` holds, plus ``row``: the position in the file.

        ``columns`` and ``where`` are fixed SQL written by the caller; every outside value goes in ``params``.
        Long text is cut to ``MAX_CELL_CHARS``; a result over the row or size limit raises ``too_large``.
        """
        # ``where`` and the columns never carry outside text: values are bound as parameters.
        sql = (f"SELECT file_row_number AS row, {', '.join(columns)} "
               f"FROM read_parquet(?, file_row_number = true) WHERE {where} LIMIT {MAX_ROWS + 1}")
        cursor = self._execute(sql, [self.source, *params])
        names = [item[0] for item in cursor.description]
        found: list[dict[str, Any]] = []
        size = 0
        while batch := self._fetch(cursor):
            for values in batch:
                cells = [value[:MAX_CELL_CHARS] if isinstance(value, str) else value for value in values]
                size += sum(len(cell) for cell in cells if isinstance(cell, str))
                found.append(dict(zip(names, cells, strict=True)))
            if len(found) > MAX_ROWS or size > MAX_TOTAL_CHARS:
                raise RemoteParquetError("too_large")
        return found

    def _fetch(self, cursor) -> list[tuple]:
        try:
            return cursor.fetchmany(FETCH_ROWS)
        except self._errors as exc:
            raise RemoteParquetError("timeout" if self._timed_out else type(exc).__name__) from exc
